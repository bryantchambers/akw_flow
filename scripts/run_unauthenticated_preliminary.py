#!/usr/bin/env python3
"""Build a fixed-terrain Angkor moat screen and run one storm on an A100."""
import argparse
import hashlib
import json
import math
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import Affine, array_bounds, from_origin
from rasterio.warp import reproject
from rasterio.windows import from_bounds
import shapefile
from shapely import make_valid
from shapely.geometry import box, mapping, shape
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
BASE = ROOT / 'assets/private/water_system'
CONFIG = ROOT / 'configs/unauthenticated_preliminary.json'


def write_json(path, value):
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    pending.replace(path)


def mask(geometries, shape_, transform):
    if not geometries:
        return np.zeros(shape_, bool)
    return rasterize([(mapping(geom), 1) for geom in geometries if not geom.is_empty],
                     out_shape=shape_, transform=transform).astype(bool)


def read_grid(dataset, band, bounds, sizes, resampling):
    window = from_bounds(*bounds, transform=dataset.transform)
    grid = dataset.read(band, window=window, out_shape=sizes, masked=True,
                        resampling=resampling)
    return np.ma.filled(grid.astype('float32'), np.nan)


def find_outfall(terrain, conduits, rain_depth, boundary, centre, side, spacing):
    """Select a downstream surface boundary on a mapped channel when available."""
    mapped = boundary & conduits
    candidates = np.flatnonzero(mapped if mapped.any() else boundary)
    if not candidates.size:
        raise ValueError(f'No valid exterior cells for the {side} boundary')
    rows, cols = terrain.shape
    rr, cc = np.unravel_index(candidates, terrain.shape)
    wet_depth = np.nan_to_num(rain_depth.ravel()[candidates])
    wet_cells = wet_depth >= .01
    if wet_cells.any():
        candidates = candidates[wet_cells]
        rr, cc = rr[wet_cells], cc[wet_cells]
    # Choose the lowest local overflow/flow section near the corner.
    # Do not cut terrain or export flow from a cell inside the moat.
    distance = np.hypot(rr-centre[0], cc-centre[1]) * spacing
    z = terrain.ravel()[candidates]
    score = z + 0.0015 * distance
    winner = int(candidates[np.argmin(score)])
    row, col = divmod(winner, cols)
    yy, xx = np.ogrid[:rows, :cols]
    near = boundary & (np.hypot(yy-row, xx-col) <= 10./spacing)
    near &= terrain <= terrain.ravel()[winner] + .30
    if mapped.any():
        near &= conduits
    near[row, col] = True
    return near, ('mapped channel at model edge' if mapped.any() else
                  'low terrain at model edge; channel connection unconfirmed')


def prepare(config_path, parent):
    cfg = json.loads(config_path.read_text())
    source = BASE / cfg['terrain_case'] / 'terrain.tif'
    pilot = BASE/'pulse_tests'/cfg['source_pulse_run']
    pulse = json.loads((pilot/'manifest.json').read_text())
    with np.load(pilot/'domain.npz') as data:
        rr, cc = np.divmod(data['north'], pulse['shape'][1])
    old = Affine(*pulse['transform'])
    loc_a = old * (float(cc.mean()+.5),float(rr.mean()+.5))
    # Audited R00001 saddle in the same UTM frame as the old pulse crop.
    loc_b = (376618.41, 1483760.55)
    source_folder = ROOT/'assets/private/humanum_danish_edna'
    features = shapefile.Reader(str(source_folder/'angkor_center_features'))
    moat_ids = {cfg['moat_id'], *cfg.get('adjacent_moat_ids', [])}
    moat_parts = [make_valid(shape(s.shape.__geo_interface__))
                  for s in features.iterShapeRecords(fields=['FID']) if s.record['FID'] in moat_ids]
    if len(moat_parts) != len(moat_ids):
        raise ValueError('Configured moat footprint missing')
    moat = unary_union(moat_parts)
    mx, my, mX, mY = moat.bounds
    dx = cfg['spacing_m']
    x0 = math.floor((mx-cfg['lateral_margin_m'])/dx) * dx
    y0 = math.floor((my-cfg['south_margin_m'])/dx) * dx
    x1 = math.ceil((mX+cfg['lateral_margin_m'])/dx) * dx
    y1 = math.ceil((max(mY, loc_a[1])+cfg['north_margin_above_inlet_m'])/dx) * dx
    bounds = (x0, y0, x1, y1)
    sizes = (round((y1-y0)/dx), round((x1-x0)/dx))
    transform = from_origin(x0, y1, dx, dx)
    crop = box(*bounds)
    water, paths = [], []
    for record in features.iterShapeRecords(fields=['TYPE']):
        kind = int(record.record['TYPE'])
        if kind not in (1, 2, 4) or not box(*record.shape.bbox).intersects(crop):
            continue
        geometry = make_valid(shape(record.shape.__geo_interface__)).intersection(crop)
        if not geometry.is_empty:
            water.append(geometry)
            if kind == 2:
                paths.append(geometry)
    traces = shapefile.Reader(str(source_folder/'angkor_center_lineartraces'))
    for record in traces.iterShapeRecords(fields=['TYPE']):
        if int(record.record['TYPE']) != 2 or not box(*record.shape.bbox).buffer(1).intersects(crop):
            continue
        geometry = make_valid(shape(record.shape.__geo_interface__).buffer(1)).intersection(crop)
        if not geometry.is_empty:
            water.append(geometry)
            paths.append(geometry)
    moat_mask = mask([moat], sizes, transform)
    conduit = mask(paths, sizes, transform)
    mapped_water = mask(water, sizes, transform)
    print(f'Domain {sizes}, {dx:g} m spacing, A {loc_a}, B {loc_b}', flush=True)
    with rasterio.open(source) as src:
        if src.crs.to_epsg() != 32648:
            raise ValueError('Expected georeferenced UTM zone 48N terrain')
        terrain = read_grid(src, 1, bounds, sizes, Resampling.average)
        shore = np.full(sizes, np.nan, dtype='float32')
        reproject(rasterio.band(src, 1), shore, dst_transform=transform,
                  dst_crs=src.crs, dst_nodata=np.nan, resampling=Resampling.max)
    case = BASE/'hydraulics_gpu_rain_20261113T142104_r60'/'final.tif'
    with rasterio.open(case) as src:
        rain60 = read_grid(src, 1, bounds, sizes, Resampling.average)
    valid = np.isfinite(terrain)
    rows, cols = sizes
    row, col = np.ogrid[:rows, :cols]
    x = x0 + (col+.5)*dx
    y = y1 - (row+.5)*dx
    d_a = np.hypot(x-loc_a[0], y-loc_a[1])
    inlet = (d_a <= 13.) & conduit & valid & ~moat_mask
    if inlet.sum() < 3:
        raise ValueError('Point A does not intersect enough cells on a mapped conduit')
    d_b = np.hypot(x-loc_b[0], y-loc_b[1])
    # Preserve subgrid bank tops near this levee because averaging can erase them.
    local = (d_b <= 14) & valid
    terrain[local] = np.maximum(terrain[local], shore[local])
    crest_row = int((y1-loc_b[1])/dx)
    crest = (row == crest_row) & (np.abs(x-loc_b[0]) <= 14) & conduit & valid
    if not crest.any():
        raise ValueError('Point B does not intersect the mapped conduit')
    terrain[crest] = np.maximum(terrain[crest], cfg['levee_spill_crest_m'])
    moat_stage = float(np.nanpercentile(terrain[moat_mask], 25) +
                       cfg['initial_moat_depth_above_terrain_p25_m'])
    # Use the old A stage as an assumption, tapered toward the surveyed moat polygon.
    wet_level = moat_stage + (pulse['north_stage_m']-moat_stage) * np.clip(
        (y-mY) / (loc_a[1]-mY), 0, 1)
    h0 = np.where(moat_mask & valid, np.maximum(moat_stage-terrain, 0), 0)
    northern_canal = (conduit & ~moat_mask & valid & (y >= mY) &
                      (np.abs(x-loc_a[0]) < 100) & (y < loc_a[1]+13))
    h0[northern_canal] = np.maximum(0, np.broadcast_to(wet_level, sizes)[northern_canal] -
                                   terrain[northern_canal])
    # Only exterior cells in the apron south of the moat may export water.
    exterior = (row == rows-1) | (col == 0) | (col == cols-1)
    apron = exterior & valid & ~moat_mask & (y <= my + 200)
    west = apron & (x < (mx+mX)/2)
    east = apron & ~west
    boundary_w, reason_w = find_outfall(terrain, conduit, rain60, west,
                                       ((y1-my)/dx,(mx-x0)/dx), 'southwest', dx)
    boundary_e, reason_e = find_outfall(terrain, conduit, rain60, east,
                                       ((y1-my)/dx,(mX-x0)/dx), 'southeast', dx)
    width = np.where(boundary_w, -dx, np.where(boundary_e, dx, 0.)).astype('float32')
    background = np.where(np.isfinite(terrain), terrain, np.nanmedian(terrain))
    # Preserve an actual terrain view, the two outlet supports and prior depth context.
    run = parent / datetime.now(timezone.utc).strftime('unauthenticated_%Y%m%dT%H%M%SZ')
    run.mkdir(parents=True, exist_ok=False)
    np.savez_compressed(run/'domain.npz', terrain=terrain, initial_depth=h0.astype('float32'),
                        backdrop=background, moat=moat_mask, conduit=conduit,
                        mapped_water=mapped_water, inlet=inlet, crest=crest, outlet_width=width,
                        previous_rain60_depth=rain60)
    snapshots = run/'code'
    snapshots.mkdir()
    code_files = (Path(__file__), ROOT/'hydraulics/preliminary_retention.py',
                  ROOT/'hydraulics/native_gpu.py', config_path)
    for path in code_files:
        shutil.copy2(path, snapshots/path.name)
    def centre(cells):
        r, c = np.where(cells)
        return list(transform * (float(c.mean()+.5), float(r.mean()+.5)))
    metadata = {
        'configuration': cfg, 'state': 'prepared', 'domain': {'spacing_m': dx, 'crs': 'EPSG:32648',
            'shape': list(sizes), 'bounds': list(array_bounds(*sizes,transform)),
            'transform': list(transform)[:6], 'valid_area_m2': float(valid.sum()*dx*dx)},
        'terrain': str(source.relative_to(ROOT)), 'moat_ids': sorted(moat_ids),
        'initial_moat_stage_m_provisional': moat_stage,
        'references_xy': {'A': list(loc_a), 'B': list(loc_b),
                          'SW': centre(boundary_w), 'SE': centre(boundary_e)},
        'controls': {'A_cells': int(inlet.sum()), 'B_cells': int(crest.sum()),
                     'SW_cells': int(boundary_w.sum()), 'SE_cells': int(boundary_e.sum()),
                     'SW_support': reason_w, 'SE_support': reason_e},
        'code_sha256': {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in code_files}
    }
    write_json(run/'manifest.json', metadata)
    write_json(parent/'latest.json', {'run': str(run)})
    print(run.resolve(), flush=True)
    return run


def execute(run, scenario_id):
    from hydraulics.preliminary_retention import simulate, TOTALS
    manifest = json.loads((run/'manifest.json').read_text())
    config = manifest['configuration']
    scenario = next(s for s in config['scenarios'] if s['id'] == scenario_id)
    case = run/scenario_id
    case.mkdir()
    history = []
    domain = dict(np.load(run/'domain.npz'))
    area = config['spacing_m']**2
    wet_threshold = config['wet_depth_m']
    moat = domain['moat']

    def snapshot(t, h, tag, rain, inflow, release):
        file = f'{int(round(t)):06d}.npz'
        np.savez_compressed(case/file, depth=h.astype('float32'), tagged_depth=tag.astype('float32'))
        history.append({'time_s': t, 'depth_file': file, 'rain_m3': rain, 'inlet_m3': inflow,
                        'tag_released_m3': release, 'water_m3': float(h.sum()*area),
                        'moat_water_m3': float(h[moat].sum()*area), 'tag_m3': float(tag.sum()*area),
                        'moat_tag_m3': float(tag[moat].sum()*area),
                        'wet_area_m2': float(np.count_nonzero(h >= wet_threshold)*area)})
        write_json(case/'progress.json', {'seconds': t, 'status': 'running'})

    depth, pulse, fields, result = simulate(domain, config, scenario, snapshot)
    np.savez_compressed(case/'diagnostics.npz', depth=depth.astype('float32'),
                        tagged_depth=pulse.astype('float32'),
                        **{k: grid.astype('float32') for k, grid in zip(TOTALS, fields)})
    write_json(case/'history.json', history)
    final_tag = result['tagged_water_m3']
    tag_release = final_tag['inlet']
    arriving = [r for r in history if r['moat_tag_m3'] > 0.001 * tag_release]
    release_end_s = config['pulse_window_min'][1] * 60
    post_release = [r for r in history if r['time_s'] >= release_end_s]
    half = next((r['time_s'] for r in post_release if r['tag_m3'] <= .5*tag_release), None)
    if half is None:
        half_crossing = None
    else:
        previous = max((r['time_s'] for r in post_release if r['time_s'] < half),
                       default=release_end_s)
        half_crossing = [previous / 3600, half / 3600]
    result.update({'status':'complete', 'scenario': scenario, 'duration_h': history[-1]['time_s']/3600,
                   'water_remaining_fraction': final_tag['final']/tag_release,
                   'median_pulse_removal_bracket_h_since_storm_start': half_crossing,
                   'first_sample_with_0_1pct_pulse_in_moat_h': arriving[0]['time_s']/3600 if arriving else None,
                   'peak_moat_tag_fraction': max(r['moat_tag_m3'] for r in history)/tag_release,
                   'final_wet_area_m2': history[-1]['wet_area_m2'],
                   'final_moat_volume_m3': history[-1]['moat_water_m3']})
    write_json(case/'summary.json', result)
    write_json(case/'progress.json', {'seconds': history[-1]['time_s'], 'status': 'complete'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    phases = parser.add_subparsers(dest='phase', required=True)
    prep = phases.add_parser('prepare')
    prep.add_argument('--config', type=Path, default=CONFIG)
    prep.add_argument('--parent', type=Path, default=BASE/'unauthenticated_preliminary')
    run = phases.add_parser('execute')
    run.add_argument('run', type=Path)
    run.add_argument('--scenario', required=True)
    args = parser.parse_args()
    if args.phase == 'prepare':
        args.parent.mkdir(parents=True,exist_ok=True)
        prepare(args.config, args.parent)
    else:
        execute(args.run, args.scenario)


if __name__ == '__main__':
    main()
