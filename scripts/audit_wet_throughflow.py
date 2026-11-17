#!/usr/bin/env python3
"""Audit saved native pulse states without running or modifying the solver.

Outputs are private-derived diagnostics. Static spill paths establish only
topographic possibility. Snapshot stage gradients do not reconstruct momentum;
only final.npz supplies signed instantaneous face discharges.
"""
import argparse
import csv
import hashlib
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import ListedColormap, LogNorm
import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.transform import Affine
from rasterio.windows import from_bounds
import shapefile
from shapely import make_valid
from shapely.geometry import box, mapping, shape
from scipy.ndimage import label
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Image, PageBreak, Spacer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hydraulics.connectivity import (face_depths, face_reachable, shortest_edge_path,
                                    shortest_face_path, spill_levels)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')


def write_csv(path, rows):
    rows = list(rows)
    if not rows:
        return
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with Path(path).open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def finite(value):
    return float(value) if np.isfinite(value) else None


def path_records(path, z, tf, initial, final, reference):
    for i, k in enumerate(path):
        r, c = np.unravel_index(k, z.shape)
        x, y = tf * (c + .5, r + .5)
        row = {'station_m': i * .5, 'index': int(k), 'row': int(r), 'column': int(c),
               'easting_m': x, 'northing_m': y, 'terrain_m': float(z[r, c]),
               'initial_reference_stage_m': float(reference[r, c]),
               'initial_depth_m': float(initial[r, c])}
        for case, a in final.items():
            row[case + '_final_depth_m'] = float(a['depth'][r, c])
            row[case + '_final_stage_m'] = float(z[r, c] + a['depth'][r, c])
        yield row


def feature_masks(meta, z, tf):
    crop = box(*meta['bounds_utm_m'])
    records, source, water = [], None, []
    path = ROOT / 'assets/private/humanum_danish_edna/angkor_center_features'
    for rec in shapefile.Reader(str(path)).iterShapeRecords():
        typ = int(rec.record['TYPE'])
        if typ not in (1, 2, 4) or not box(*rec.shape.bbox).intersects(crop):
            continue
        geom = make_valid(shape(rec.shape.__geo_interface__))
        clipped = geom.intersection(crop)
        if clipped.is_empty:
            continue
        fid = str(rec.record['FID'])
        water.append((mapping(clipped), 1))
        mask = rasterize([(mapping(clipped), 1)], out_shape=z.shape, transform=tf).astype(bool)
        records.append({'id': fid, 'type': typ, 'full_area_m2': geom.area,
                        'clipped_area_m2': clipped.area, 'fraction_in_crop': clipped.area / geom.area,
                        'raster_cells': int(mask.sum())})
        if fid == 'ANG_F_09042':
            source = mask
    if source is None:
        raise ValueError('Expected source canal ANG_F_09042 missing')
    return source, records


def static_routes(z, source, conduit, labels, north, outlets, reference, out, tf, initial, final):
    rows = np.arange(z.shape[0])[:, None]
    targets = {'row256': conduit & (rows == 256), 'row512': conduit & (rows == 512),
               'moat': labels == 1, 'north': np.zeros_like(conduit),
               'crop_outlets': np.zeros_like(conduit)}
    targets['north'].ravel()[north] = True
    targets['crop_outlets'].ravel()[outlets] = True
    results, paths = [], {}
    for restriction, allowed in [('all_native_cells', np.isfinite(z)),
                                 ('mapped_conduit_and_storage', conduit | (labels > 0))]:
        levels = spill_levels(z, source, allowed)
        deficits = spill_levels(z - reference, source, allowed)
        for name, target in targets.items():
            level = float(levels[target].min())
            path = shortest_face_path(allowed & (z <= level), source, target) if np.isfinite(level) else np.array([], int)
            record = {'restriction': restriction, 'target': name, 'spill_elevation_m': finite(level),
                      'minimum_uniform_addition_to_reference_stage_m': finite(deficits[target].min()),
                      'face_count': max(0, len(path) - 1), 'length_m': max(0, len(path) - 1) * .5}
            if len(path):
                k = int(path[np.argmax(z.ravel()[path])])
                r, c = np.unravel_index(k, z.shape)
                x, y = tf * (c + .5, r + .5)
                record.update(crest_index=k, crest_row=int(r), crest_column=int(c),
                              crest_easting_m=x, crest_northing_m=y,
                              crest_reference_stage_m=float(reference[r, c]),
                              crest_initial_depth_m=float(initial[r, c]))
                filename = 'route_' + restriction + '_' + name + '.csv'
                write_csv(out / filename, path_records(path, z, tf, initial, final, reference))
                record['path_csv'] = filename
                paths[(restriction, name)] = path
                if name == 'moat':
                    # Cells that connect to the source strictly below the spill
                    # threshold exclude the moat behind the controlling saddle.
                    # This is static storage bookkeeping, not a filling time.
                    pool = allowed & (levels < level)
                    capacity = float(np.maximum(level - z[pool], 0).sum(dtype=float) * .25)
                    record['pre_spill_pool_area_m2'] = float(pool.sum() * .25)
                    record['uniform_crest_stage_pool_water_m3'] = capacity
                    for case, a in final.items():
                        current = float(a['depth'][pool].sum(dtype=float) * .25)
                        record[case + '_water_in_pre_spill_pool_m3'] = current
                        record[case + '_uniform_pool_fill_deficit_m3'] = capacity - current
            results.append(record)
    write_csv(out / 'static_spill_routes.csv', results)
    return results, paths, targets


def describe_reach(reached, h, m, labels, conduit, targets):
    r = np.nonzero(reached)[0]
    rec = {'reachable_cells': int(reached.sum()), 'maximum_row': int(r.max()),
           'water_in_source_reachable_m3': float(h[reached].sum(dtype=float) * .25),
           'tracer_in_source_reachable_kg': float(m[reached].sum(dtype=float) * .25),
           'off_mapped_conduit_and_storage_water_m3': float(h[reached & ~conduit & (labels == 0)].sum(dtype=float) * .25)}
    for name, target in targets.items():
        rec[name + '_reachable_cells'] = int((reached & target).sum())
    return rec


def snapshots_audit(run, z, d, targets, path, out):
    seeds, labels, conduit = d['source_indices'], d['labels'], d['conduit']
    rr, cc = np.indices(z.shape)
    records, stage_records, maps = [], [], {}
    for case in ['control', 'stage_pulse']:
        routing = json.loads((run / case / 'routing.json').read_text())
        union_e = np.zeros((z.shape[0], z.shape[1] - 1), bool)
        union_s = np.zeros((z.shape[0] - 1, z.shape[1]), bool)
        persistent_e, persistent_s = None, None
        for snapshot in routing['snapshots']:
            t = float(snapshot['time_s'])
            with np.load(run / case / snapshot['file']) as a:
                h = a['depth'].astype(float)
                m = a['mass_per_area'].astype(float)
            ex, sy = face_depths(z, h)
            e, s = ex > 1e-6, sy > 1e-6
            union_e |= e; union_s |= s
            if t >= 600:
                if persistent_e is None:
                    persistent_e, persistent_s = e.copy(), s.copy()
                else:
                    persistent_e &= e; persistent_s &= s
            eta = z + h
            for threshold in [1e-6, .001, .01, .05]:
                reached = face_reachable(ex > threshold, sy > threshold, seeds)
                rec = {'case': case, 'time_s': t, 'face_depth_threshold_m': threshold,
                       **describe_reach(reached, h, m, labels, conduit, targets)}
                records.append(rec)
                if threshold == 1e-6 and t in [0, 600, 960, 3600]:
                    maps[(case, int(t))] = (h.copy(), reached, m.copy())
            # This is only a gradient graph; snapshots do not contain momentum.
            downhill = face_reachable(e & (eta[:, :-1] > eta[:, 1:] + 1e-7),
                                      s & (eta[:-1] > eta[1:] + 1e-7), seeds,
                                      west=e & (eta[:, 1:] > eta[:, :-1] + 1e-7),
                                      north=s & (eta[1:] > eta[:-1] + 1e-7))
            k = path[np.argmax(z.ravel()[path])]
            pa, pb = path[:-1], path[1:]
            horizontal = np.abs(pb - pa) == 1
            smaller = np.minimum(pa, pb)
            r0, c0 = np.unravel_index(smaller, z.shape)
            route_face_depths = np.empty(len(pa))
            route_face_depths[horizontal] = ex[r0[horizontal], c0[horizontal]]
            route_face_depths[~horizontal] = sy[r0[~horizontal], c0[~horizontal]]
            mass = float(m.sum(dtype=float) * .25)
            stage_records.append({'case': case, 'time_s': t,
                'source_stage_min_m': float(eta.ravel()[seeds].min()),
                'source_stage_median_m': float(np.median(eta.ravel()[seeds])),
                'source_stage_max_m': float(eta.ravel()[seeds].max()),
                'crest_depth_m': float(h.ravel()[k]),
                'route_dry_cells': int(np.count_nonzero(h.ravel()[path] <= 1e-6)),
                'route_minimum_face_depth_m': float(route_face_depths.min()),
                'downhill_stage_graph_row256_cells': int((downhill & targets['row256']).sum()),
                'downhill_stage_graph_moat_cells': int((downhill & targets['moat']).sum()),
                'tracer_mass_kg': mass,
                'tracer_centroid_row': float((m * rr).sum() / m.sum()) if mass else None,
                'tracer_centroid_column': float((m * cc).sum() / m.sum()) if mass else None,
                'tracer_south_of_row256_kg': float(m[257:].sum(dtype=float) * .25),
                'tracer_in_moat_kg': float(m[labels == 1].sum(dtype=float) * .25)})
            if t % 600 == 0:
                print(f'{case}: saved-state audit {t:.0f}s', flush=True)
        for name, e, s in [('time_union_of_saved_faces', union_e, union_s),
                           ('faces_active_in_every_saved_state_600_to_3600', persistent_e, persistent_s)]:
            reached = face_reachable(e, s, seeds)
            records.append({'case': case, 'time_s': name, 'face_depth_threshold_m': 1e-6,
                            **describe_reach(reached, h, m, labels, conduit, targets)})
    write_csv(out / 'saved_face_connectivity.csv', records)
    write_csv(out / 'saved_stages_and_tracer.csv', stage_records)
    return records, stage_records, maps


def final_flux_audit(z, d, targets, final, out, tf):
    records, sections, paths = [], [], {}
    for case, a in final.items():
        h, m = a['depth'], a['mass_per_area']
        qx, qy = a['qx'][:, :-1], a['qy'][:-1]
        for threshold in [1e-12, 1e-8, 1e-5]:
            reached = face_reachable(qx > threshold, qy > threshold, d['source_indices'],
                                     west=qx < -threshold, north=qy < -threshold)
            records.append({'case': case, 'absolute_face_discharge_cutoff_m2_s': threshold,
                            **describe_reach(reached, h, m, d['labels'], d['conduit'], targets)})
            if threshold == 1e-8:
                for name in ['row256', 'row512', 'moat']:
                    path = shortest_edge_path(qx > threshold, qy > threshold, d['source_indices'], targets[name],
                                              west=qx < -threshold, north=qy < -threshold)
                    paths[(case, name)] = path
                    if len(path):
                        write_csv(out / ('final_flux_directed_route_' + case + '_' + name + '.csv'),
                                  path_records(path, z, tf, d['initial_depth'], final, z + d['initial_depth']))
        for r in range(z.shape[0] - 1):
            q = a['qy'][r] * .5
            sections.append({'case': case, 'face_row': r, 'northing_m': (tf * (0, r + 1))[1],
                             'all_columns_positive_m3_s': float(np.maximum(q, 0).sum()),
                             'all_columns_reverse_m3_s': float(np.maximum(-q, 0).sum()),
                             'all_columns_net_m3_s': float(q.sum()),
                             'mapped_conduit_net_m3_s': float(q[d['conduit'][r]].sum())})
    write_csv(out / 'final_directed_flux_connectivity.csv', records)
    write_csv(out / 'final_full_width_sections.csv', sections)
    return records, sections, paths


def gauge_audit(run, out):
    rows, budgets, hydro = [], {}, {}
    for case in ['control', 'stage_pulse', 'timestep_check']:
        routing = json.loads((run / case / 'routing.json').read_text())
        summary = json.loads((run / case / 'summary.json').read_text())
        records = routing['records']
        times = np.array([r['time_s'] for r in records])
        hydro[case] = {'times': times, 'gauge': np.array([r['gauge_cumulative'] for r in records]),
                       'boundary': np.array([r['boundary_cumulative'] for r in records]),
                       'zones': np.array([r['zone_water_and_tracer'] for r in records])}
        budgets[case] = {'water': summary['water_budget'], 'tracer': summary['tracer_budget']}
        for kind, names in [('gauge', routing['gauges']), ('boundary', routing['boundaries'])]:
            values = hydro[case][kind]
            for i, name in enumerate(names):
                end = values[-1, i]
                late = times >= 3000
                late_net = np.diff(values[late, i, 0] - values[late, i, 1]) / np.diff(times[late])
                rows.append({'case': case, 'kind': kind, 'name': name,
                             'positive_water_m3': float(end[0]), 'negative_water_m3': float(end[1]),
                             'net_water_m3': float(end[0] - end[1]),
                             'positive_tracer_kg': float(end[2]), 'negative_tracer_kg': float(end[3]),
                             'last10min_mean_net_m3_s': float(late_net.mean()),
                             'last10min_net_range_m3_s': float(np.ptp(late_net))})
    write_csv(out / 'measured_gauges_and_boundaries.csv', rows)
    return rows, budgets, hydro


def profiles(z, source_canal, initial, final, reference, out):
    rows = []
    for r in range(z.shape[0]):
        columns = np.flatnonzero(source_canal[r])
        if not len(columns):
            continue
        bed = z[r, columns]
        c = int(columns[np.argmin(bed)])
        row = {'row': r, 'south_from_crop_north_m': (r + .5) * .5,
               'feature_raster_width_m': len(columns) * .5, 'minimum_bed_column': c,
               'bed_min_m': float(bed.min()), 'bed_p05_m': float(np.percentile(bed, 5)),
               'bed_p25_m': float(np.percentile(bed, 25)), 'bed_p50_m': float(np.median(bed)),
               'bed_p95_m': float(np.percentile(bed, 95)),
               'initial_reference_stage_m': float(reference[r, c]),
               'initial_wet_fraction': float(np.mean(initial[r, columns] > 1e-6))}
        for case, a in final.items():
            row[case + '_stage_at_minimum_bed_m'] = float(z[r, c] + a['depth'][r, c])
            row[case + '_wet_fraction'] = float(np.mean(a['depth'][r, columns] > 1e-6))
        rows.append(row)
    write_csv(out / 'canal_ANG_F_09042_row_profiles.csv', rows)
    selected = []
    for r in [0, 80, 194, 256, 400, 476, 479, 512, 600, 635]:
        for c in np.flatnonzero(source_canal[r]):
            selected.append({'row': r, 'column': int(c), 'terrain_m': float(z[r, c]),
                             'initial_depth_m': float(initial[r, c]),
                             'control_final_depth_m': float(final['control']['depth'][r, c]),
                             'stage_pulse_final_depth_m': float(final['stage_pulse']['depth'][r, c])})
    write_csv(out / 'selected_cross_sections.csv', selected)
    return rows


def plot_maps(z, d, paths, final_paths, maps, out):
    route = paths[('all_native_cells', 'moat')]
    pr, pc = np.unravel_index(route, z.shape)
    source = np.unravel_index(d['source_indices'], z.shape)
    fig, axes = plt.subplots(1, 3, figsize=(15, 7), layout='constrained')
    for ax, t in zip(axes, [0, 960, 3600]):
        h, reached, m = maps[('stage_pulse', t)]
        ax.imshow(z, cmap='terrain', vmin=20.2, vmax=24, extent=[0, 640, 640, 0])
        overlay = np.ma.masked_where(~(h > .001), np.where(reached, 2, 1))
        ax.imshow(overlay, cmap=ListedColormap(['#57bfd2', '#2047a3']), vmin=1, vmax=2,
                  alpha=.8, extent=[0, 640, 640, 0], interpolation='nearest')
        ax.contour(d['labels'] == 1, levels=[.5], colors=['#c22994'], linewidths=.7,
                   extent=[0, 640, 640, 0], origin='upper')
        ax.plot((pc + .5) * .5, (pr + .5) * .5, color='#f0a524', lw=1, label='Minimum-spill path')
        ax.scatter((source[1] + .5) * .5, (source[0] + .5) * .5, s=.3, c='#b72f2f')
        ax.scatter([288.75], [239.75], marker='x', color='black', s=60)
        for r, label_ in [(256, 'gauge 1'), (512, 'gauge 2')]:
            ax.axhline((r + 1) * .5, color='#333', lw=.6, ls='--')
            ax.text(8, (r + 1) * .5 - 3, label_, fontsize=7, bbox={'facecolor': 'white', 'alpha': .7, 'edgecolor': 'none'})
        ax.set(title=f'Stage-pulse state {t / 60:.0f} min', xlabel='East from crop west (m)', ylabel='South from crop north (m)')
        ax.set_xlim(200, 450); ax.set_ylim(390, 0)
    axes[0].legend(loc='lower right', fontsize=8)
    fig.suptitle('Dark blue: wet water linked to source; cyan: other wet pockets; black cross: dry terrain saddle\n'
                 'Mapped moat boundary in magenta. Wet area display >1 mm; connectivity uses solver cutoff 1 micrometre.')
    fig.savefig(out / 'wet_connectivity_maps.png', dpi=180); plt.close(fig)

    fig, axes = plt.subplots(1, 2, figsize=(12, 6), layout='constrained')
    h, reached, m = maps[('stage_pulse', 3600)]
    for ax in axes:
        ax.imshow(z, cmap='Greys', vmin=20, vmax=23, extent=[0, 640, 640, 0])
        ax.contour(d['conduit'], levels=[.5], colors=['#298c59'], linewidths=.6,
                   extent=[0, 640, 640, 0], origin='upper')
        ax.set_xlim(250, 375); ax.set_ylim(270, 0)
        ax.set(xlabel='East from crop west (m)', ylabel='South from crop north (m)')
    axes[0].imshow(np.ma.masked_where(m <= 1e-12, m), cmap='magma', norm=LogNorm(1e-12, max(m.max(), 1e-12)),
                   extent=[0, 640, 640, 0])
    path = final_paths[('stage_pulse', 'row256')]
    if len(path):
        r, c = np.unravel_index(path, z.shape)
        axes[0].plot((c + .5) * .5, (r + .5) * .5, color='cyan', lw=.8)
    axes[0].set_title('Final tracer mass/area; cyan route follows final signed flux')
    image = axes[1].imshow(np.ma.masked_where(h <= 1e-6, h), cmap='Blues', vmin=0, vmax=.5,
                            extent=[0, 640, 640, 0])
    axes[1].scatter([288.75], [239.75], marker='x', color='red', s=60)
    axes[1].set_title('Final water depth; red cross is the dry saddle')
    fig.colorbar(image, ax=axes[1], label='Depth (m)', shrink=.7)
    fig.savefig(out / 'tracer_storage_and_routes.png', dpi=170); plt.close(fig)


def plot_profiles(profile, pathrows, meta, stages, hydro, sections, out):
    fig, axes = plt.subplots(2, 2, figsize=(14, 9), layout='constrained')
    p = profile; x = np.array([r['south_from_crop_north_m'] for r in p])
    axes[0, 0].fill_between(x, [r['bed_min_m'] for r in p], [r['bed_p95_m'] for r in p], color='#b9a67b', alpha=.5, label='Row minimum to p95 terrain')
    axes[0, 0].plot(x, [r['bed_min_m'] for r in p], color='#6e5930', label='Row minimum (may jump sideways)')
    axes[0, 0].plot(x, [r['initial_reference_stage_m'] for r in p], '--', color='#b5303b', label='Assumed initial stage')
    axes[0, 0].plot(x, [r['stage_pulse_stage_at_minimum_bed_m'] if r['stage_pulse_wet_fraction'] else np.nan for r in p], color='#247cbd', label='Final WSE at row-minimum bed')
    axes[0, 0].axhline(meta['north_stage_m'], color='#333', ls=':', label='North baseline stage')
    axes[0, 0].set(title='Mapped canal terrain / imposed levels', xlabel='South from crop north (m)', ylabel='Elevation (provisional m)', ylim=(20, 23))
    axes[0, 0].legend(fontsize=7)
    q = pathrows; station = [r['station_m'] for r in q]
    axes[0, 1].plot(station, [r['terrain_m'] for r in q], color='#6e5930', label='Terrain on face-contiguous minimum-spill route')
    axes[0, 1].plot(station, [r['initial_reference_stage_m'] for r in q], '--', color='#b5303b', label='Initial reference surface')
    axes[0, 1].plot(station, [r['stage_pulse_final_stage_m'] if r['stage_pulse_final_depth_m'] > 1e-6 else np.nan for r in q], color='#247cbd', label='Final WSE (dry gaps omitted)')
    axes[0, 1].axhline(meta['north_stage_m'] + .15, color='#333', ls=':', label='North pulse peak stage')
    axes[0, 1].set(title='Source to moat: actual cell-connected route', xlabel='Route station (m)', ylabel='Elevation (provisional m)')
    axes[0, 1].legend(fontsize=7)
    for case, color in [('control', '#247cbd'), ('stage_pulse', '#c36427')]:
        s = [r for r in stages if r['case'] == case]
        axes[1, 0].plot([r['time_s'] / 60 for r in s], [r['source_stage_median_m'] for r in s], color=color, label=case + ' source median')
        sec = [r for r in sections if r['case'] == case and r['face_row'] <= 650]
        axes[1, 1].plot([(r['face_row'] + 1) * .5 for r in sec], [r['all_columns_net_m3_s'] for r in sec], color=color, label=case)
    axes[1, 0].axhline(21.39154815673828, color='#333', ls=':', label='Lowest source-to-moat saddle')
    axes[1, 0].set(title='Source drains first, then slowly refills', xlabel='Time (min)', ylabel='Source water surface (m)')
    axes[1, 0].legend(fontsize=7)
    axes[1, 1].axhline(0, color='#999', lw=.6)
    axes[1, 1].set(title='Final full-crop-width signed discharge', xlabel='South from crop north (m)', ylabel='Southward discharge (m³/s)')
    axes[1, 1].legend(fontsize=7)
    for ax in axes.flat: ax.grid(alpha=.2)
    fig.savefig(out / 'terrain_levels_and_final_flux.png', dpi=170); plt.close(fig)

    fig, axes = plt.subplots(1, 3, figsize=(15, 4.5), layout='constrained')
    for case, color in [('control', '#247cbd'), ('stage_pulse', '#c36427')]:
        h = hydro[case]; t = h['times']; dt = np.diff(t)
        for j in [0, 1]:
            q = np.diff(h['gauge'][:, j, 0] - h['gauge'][:, j, 1]) / dt
            axes[j].plot(t[1:] / 60, q, color=color, label=case)
        axes[2].plot(t / 60, h['zones'][:, 0, 0] - h['zones'][0, 0, 0], color=color, label=case)
    for ax, title, ylabel in zip(axes, ['First canal gauge', 'Second canal gauge: separate downstream pocket', 'Channel/land storage change'], ['Southward discharge (m³/s)', 'Southward discharge (m³/s)', 'Volume change (m³)']):
        ax.set(title=title, xlabel='Time (min)', ylabel=ylabel); ax.grid(alpha=.2); ax.legend(fontsize=8)
    fig.savefig(out / 'measured_flux_and_storage.png', dpi=170); plt.close(fig)


def plot_crest(z, canal, final, path, crest, out):
    r, c = crest['crest_row'], crest['crest_column']
    rlo, rhi, clo, chi = r - 30, r + 31, c - 45, c + 46
    x = (np.arange(clo, chi) + .5) * .5
    y = (np.arange(rlo, rhi) + .5) * .5
    fig, axes = plt.subplots(2, 2, figsize=(13, 8), layout='constrained')
    im = axes[0, 0].imshow(z[rlo:rhi, clo:chi], origin='upper', extent=[clo * .5, chi * .5, rhi * .5, rlo * .5], cmap='terrain', vmin=20.2, vmax=22.2)
    contours = axes[0, 0].contour(x, y, z[rlo:rhi, clo:chi], levels=[21.0, 21.2, crest['spill_elevation_m'], 21.6], colors='black', linewidths=.5)
    axes[0, 0].clabel(contours, fontsize=7, fmt='%.2f')
    axes[0, 0].contour(x, y, canal[rlo:rhi, clo:chi], levels=[.5], colors=['#b222a0'], linewidths=1)
    pr, pc = np.unravel_index(path, z.shape)
    keep = (pr >= rlo) & (pr < rhi) & (pc >= clo) & (pc < chi)
    axes[0, 0].plot((pc[keep] + .5) * .5, (pr[keep] + .5) * .5, color='red', lw=1.5)
    axes[0, 0].scatter([(c + .5) * .5], [(r + .5) * .5], marker='x', color='black', s=70)
    axes[0, 0].set(title='Terrain, mapped canal edge and minimum-spill path', xlabel='East from crop west (m)', ylabel='South from crop north (m)')
    fig.colorbar(im, ax=axes[0, 0], shrink=.7, label='Elevation (m)')
    h = final['stage_pulse']['depth'][rlo:rhi, clo:chi]
    im = axes[0, 1].imshow(np.ma.masked_where(h <= 1e-6, h), origin='upper', extent=[clo * .5, chi * .5, rhi * .5, rlo * .5], cmap='Blues', vmin=0, vmax=.6)
    axes[0, 1].set_facecolor('#ddd')
    axes[0, 1].contour(x, y, canal[rlo:rhi, clo:chi], levels=[.5], colors=['#b222a0'], linewidths=1)
    axes[0, 1].scatter([(c + .5) * .5], [(r + .5) * .5], marker='x', color='red', s=70)
    axes[0, 1].set(title='Final water depth: grey is dry', xlabel='East from crop west (m)', ylabel='South from crop north (m)')
    fig.colorbar(im, ax=axes[0, 1], shrink=.7, label='Depth (m)')
    for row in [475, 479, 485]:
        axes[1, 0].plot(x, z[row, clo:chi], label=f'Row {row}')
    axes[1, 0].axhline(crest['spill_elevation_m'], ls=':', color='#333', label='Controlling saddle level')
    axes[1, 0].set(title='East-west terrain sections around the break', xlabel='East from crop west (m)', ylabel='Elevation (m)', ylim=(20, 22.5))
    for col in [562, 577, 581]:
        axes[1, 1].plot(y, z[rlo:rhi, col], label=f'Column {col}')
    axes[1, 1].axhline(21.189, ls=':', color='#247cbd', label='Final upstream pool ~21.189 m')
    axes[1, 1].axhline(20.6756, ls=':', color='#c36427', label='Downstream pool ~20.676 m')
    axes[1, 1].set(title='North-south terrain sections across the ridge', xlabel='South from crop north (m)', ylabel='Elevation (m)', ylim=(20, 22.5))
    for ax in axes[1]: ax.legend(fontsize=7); ax.grid(alpha=.2)
    fig.suptitle('The model contains a resolved dry ridge; its real-world identity and submerged geometry remain unverified')
    fig.savefig(out / 'crest_neighbourhood_and_sections.png', dpi=180); plt.close(fig)


def make_pdf(out, summary):
    styles = getSampleStyleSheet(); story = []
    def p(text, style='BodyText'):
        story.append(Paragraph(escape(text), styles[style])); story.append(Spacer(1, 6))
    def page(title, paragraphs, image=None):
        if story: story.append(PageBreak())
        p(title, 'Title')
        for text in paragraphs: p(text)
        if image:
            import PIL.Image
            with PIL.Image.open(out / image) as im: width, height = im.size
            w = 760; h = w * height / width
            if h > 365: w *= 365 / h; h = 365
            story.append(Image(str(out / image), width=w, height=h))
    route = summary['primary_moat_route']; control = summary['final_source_regions']['control']; pulse = summary['final_source_regions']['stage_pulse']
    page('Why the saved pulse has no wet throughflow to the moat', [
        'Saved run: pulse_20261116T111650. Investigation uses original 0.5 m terrain, 31 states per case at 120 s spacing, cumulative gauge fluxes every 10 s, and final signed face fluxes. No hydraulic or GPU simulation was run, and no terrain was excavated or conditioned.',
        'Two distinct limits explain the result. The source is wet-connected to the first canal gauge, and final signed discharge also points along a route there. Nevertheless almost the entire 1 kg tracer pulse remains upstream: first-gauge gross forward crossing is only 1.30534e-12 kg. This is slow advection/storage, not a resolved tracer arrival.',
        f'The source-to-moat route is broken by dry terrain. The lowest face-connected terrain saddle is {route["spill_elevation_m"]:.6f} m at row {route["crest_row"]}, column {route["crest_column"]}. Every saved source-connected component stops at row 475 or 476. Neither row 512 nor the moat is reached, even by the union of faces wet at different saved times.',
        f'The base north stage {summary["north_stage_m"]:.6f} m is {summary["crest_above_baseline_north_m"]:.6f} m below this saddle; the 15-minute peak stage has {summary["pulse_peak_above_crest_m"]:.3f} m of potential head above it. A brief peak at the crop edge does not establish that head at the saddle. The saddle remains dry in every saved state.',
        'These are numerical and geometric findings about a hypothetical controlled crop. They do not establish an ancient channel bed, historical water level or observed travel time.'
    ])
    page('Wet faces, the dry saddle and reachable water', [
        'The solver exchanges water only across shared raster faces. Face depth is max(WSE_a,WSE_b) minus max(bed_a,bed_b); this audit applies the same 1e-6 m dry cutoff and also checks 1 mm, 1 cm and 5 cm sensitivity. Diagonal contact cannot create a route.',
        'Dark blue water belongs to the source-reachable face graph. Cyan water is in other wet pockets. A mapped canal outline can bridge dry beds on a map without passing water. A static terrain route exists, but needs a suitable water surface and a sustained hydraulic gradient.'
    ], 'wet_connectivity_maps.png')
    page('Terrain, initialization and boundary controls', [
        f'The minimum-spill route to the moat is {route["length_m"]:.1f} m long. The same saddle and route optimum occur when paths are restricted to mapped conduit plus storage and when all native cells are allowed. No lower bypass inside this crop avoids the saddle.',
        f'The initial assumed surface at the saddle is {route["crest_reference_stage_m"]:.6f} m, leaving {route["spill_elevation_m"] - route["crest_reference_stage_m"]:.3f} m of local deficit. All mapped water was initialized under a north-to-moat stage interpolation; this does not remove terrain ridges and is not an equilibrium starting solution. Source median WSE falls from about 21.299 m to 21.137 m by 10 min in the control.',
        f'A static uniform pool at the saddle elevation would hold {route["uniform_crest_stage_pool_water_m3"]:.1f} m3 in terrain connected strictly below the spill threshold. Relative to the saved pulse final state, that requires another {route["stage_pulse_uniform_pool_fill_deficit_m3"]:.1f} m3. This is storage bookkeeping, not a forecast of filling duration or discharge.',
        'Both cases continue redistributing and filling upstream storage after an hour. A large total boundary inflow is therefore not evidence of throughflow to the moat. North/east/south stages are clamped artificial crop reservoirs, and the outlet stage is a percentile assumption. The saved crop contains only 23.662% of the mapped moat.',
        'The row-minimum terrain profile is useful for seeing cross-section changes, but its minima can jump sideways. The second panel follows an actual four-neighbour minimum-spill path.'
    ], 'terrain_levels_and_final_flux.png')
    page('The dry break is a resolved ridge in the saved terrain', [
        'All mapped canal cells in rows 477-484 are dry in the saved final pulse state: a 4 m belt along the north-south direction, across roughly 21 m of mapped canal width. Upstream and downstream water lie in separate pools. This is wider than one isolated terrain pixel.',
        'The lowest point in a single row does not necessarily lie on the lowest connected route: at row 479 the cross-section minimum is 21.317 m, while the face-connected controlling saddle is 21.392 m. A lateral shift through neighbouring cells is required, which is why row minima alone underestimate the passage threshold.',
        'The magenta line is the mapped canal edge; the red line follows the computed terrain path. These terrain sections flag where bed, banks and any crossing structures need evidence review. They do not identify a culvert, bridge, gate or archaeological phase.'
    ], 'crest_neighbourhood_and_sections.png')
    page('Where the water and tracer go', [
        f'At one hour, source-connected water is {pulse["water_in_source_reachable_m3"]:.3f} m3 in the pulse case and {control["water_in_source_reachable_m3"]:.3f} m3 in the control: a difference of {pulse["water_in_source_reachable_m3"] - control["water_in_source_reachable_m3"]:.3f} m3. Only {pulse["off_mapped_conduit_and_storage_water_m3"]:.3f} m3 of this water lies outside mapped conduit/storage. Local channel storage dominates the pulse effect; the separate mapped side-storage gauge records zero exchange.',
        'The final tracer centroid is at row 156.144, about 36.6 m south of its position just after injection at 12 min. The first gauge is at row 256, approximately 85 m south of the injection footprint. Its wet connection is real, but almost none of the pulse reaches it during the saved hour.',
        'The second canal gauge has some water movement from its own initialized downstream pocket. Moat boundary exchange also includes initial water redistribution and artificial east/south reservoir exchange. Neither is evidence that source water crossed the dry saddle.',
        'Final signed flux reaches the first gauge at tested per-width discharge cutoffs from 1e-12 to 1e-5 m2/s; it never reaches the second gauge or moat. Full-width discharge across rows 476 and 479 is exactly zero in both saved final states. Snapshot WSE gradients are recorded separately and are not substituted for momentum flux.'
    ], 'tracer_storage_and_routes.png')
    page('Observed fluxes are still dominated by storage adjustment', [
        'Positive gauge direction is southward at canal rows and outward from moat/side storage at their internal perimeters. Boundary positive direction is external inflow. CSV files retain gross forward and reverse totals so exchange is not hidden by netting.',
        'The stage pulse adds approximately 120.995 m3 to the source-connected region, while the cropped moat ends about 0.017 m3 lower than the control. The shared downstream motion is not a transported pulse response. Tiny nonzero numerical tails are not assigned arrival times or fitted residence-time distributions.',
        'A strict uninterrupted throughflow claim would need both active faces and a persistent signed flow route. The available 120 s snapshots can miss brief wetting events, and only final states store signed momentum. The 10 s cumulative gauges establish actual integrated crossings at existing sections, but cannot reconstruct every face through time.'
    ], 'measured_flux_and_storage.png')
    page('Bathymetry evidence and the smallest useful next test', [
        'Verified input: the run terrain is bit-for-bit equal to the corresponding crop of the supplied Huma-Num DTM and the intermediate GPU terrain. It is a 0.5 m raster in EPSG:32648. Feature ANG_F_09042 supplies the mapped canal footprint; ANG_F_00081 supplies the moat polygon. The vector fields classify features, but supply no measured submerged bed or structure invert.',
        'Unverified: vertical units/datum, submerged-bed treatment, ridge/crossing identity, culvert or gate inverts and historical stage/operation. TIFF tags contain no vertical datum or bathymetric completeness statement. A present-day DTM ridge could represent real raised terrain, a structure, vegetation/processing effects or unobserved submerged geometry; this audit cannot choose between them. Preserve the ridge until evidence resolves it.',
        'The 2.18 mm difference between base north stage and the numerical saddle is far smaller than any verified vertical accuracy here, because no source accuracy is supplied. It describes this particular raster/forcing configuration and is not a defensible field threshold.',
        'Priority 1: inspect the saved crest cross-section and nearby mapped geometry against source imagery/survey information. Request or locate bed and bank transects, road/culvert/gate geometry, vertical reference and observed stages. Do not lower beds merely to force tracer recovery.',
        'Priority 2: run one explicitly hypothetical WATER-ONLY continuation on unchanged geometry, holding the existing peak north stage (21.539368 m) while retaining the disclosed outlet controls. Start from the saved stage-pulse final state and include its saved face momentum if supported, or disclose a momentum restart. Do not inject another pulse yet. This isolates the short pulse duration / storage filling explanation without changing bathymetry.',
        'Gate A: record native face depth and signed flux at 10 s or finer around rows 450-520, plus complete source-to-moat path diagnostics and full-width section fluxes. Require an uninterrupted path with at least 1 cm face depth and same-direction nontrivial flux (screening cutoff 1e-5 m2/s; report sensitivity).',
        'Gate B: after a route appears, require stable inflow/outflow and storage over at least 10 min: section net-flow mismatch <=5% and storage-rate magnitude <=5% of throughflow, with <=5% drift across that window. These are proposed numerical screening gates, not physical calibration; tolerances need review if flows are near zero. Stop at a predefined compute/time limit and report failure if the gate does not pass.',
        'Gate C: check high-Froude faces, timestep sensitivity and water budget before tracer. Only then inject a small known conservative pulse on the established flow and require meaningful downstream mass recovery before fitting arrival or residence-time metrics. If sustained peak stage still fails to connect, inspect all controls and uncertainty; use evidence-backed geometry scenarios rather than automatic channel excavation.'
    ])
    page('Reproduction and audit limits', [
        'Run: /maps/projects/caeg/people/gfx654/miniforge3/envs/qmodel/bin/python scripts/audit_wet_throughflow.py',
        'Tests: /maps/projects/caeg/people/gfx654/miniforge3/envs/qmodel/bin/python -m unittest tests.test_connectivity -v',
        'audit.json contains numerical findings, original source provenance and preserved input hashes. static_spill_routes.csv and route_*.csv contain native-cell terrain paths and bottlenecks; canal_ANG_F_09042_row_profiles.csv and selected_cross_sections.csv retain cross-section samples.',
        'saved_face_connectivity.csv contains four face-depth thresholds at every saved control/pulse time, plus persistent-face and union-face diagnostics. The union is only a generous topological possibility and is not a time-respecting trajectory. saved_stages_and_tracer.csv contains local stage and tracer movement.',
        'final_directed_flux_connectivity.csv and final_full_width_sections.csv report actual last-step flux connectivity and every full-width southward section. measured_gauges_and_boundaries.csv reports the original integrated observations for control, stage pulse and timestep check.',
        'No inference here validates the local-inertial solver in high-Froude conditions or calibrates roughness/dispersion. Numerical agreement, geometry, hydrodynamic stationarity and field/historical validity are separate acceptance gates. All maps and coordinates are private-derived source material.'
    ])
    SimpleDocTemplate(str(out / 'Wet_throughflow_investigation.pdf'), pagesize=landscape(A4),
                      leftMargin=35, rightMargin=35, topMargin=28, bottomMargin=25,
                      title='Wet throughflow investigation: saved pulse_20261116T111650', author='QModel audit').build(story)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run', type=Path, default=ROOT / 'assets/private/water_system/pulse_tests/pulse_20261116T111650')
    p.add_argument('--output', type=Path, default=ROOT / 'knowledge/Fixed-terrain model/Wet throughflow investigation')
    args = p.parse_args(); run = args.run.resolve(); out = args.output.resolve(); out.mkdir(parents=True, exist_ok=True)
    meta = json.loads((run / 'manifest.json').read_text())
    with np.load(run / 'domain.npz') as data: d = {k: data[k] for k in data.files}
    z = d['terrain']; tf = Affine(*meta['transform'])
    if z.shape != (1280, 1280) or not np.isfinite(z).all():
        raise ValueError('This bounded audit expects the complete saved 1280 x 1280 domain')
    input_paths = [run / 'domain.npz', run / 'manifest.json']
    input_paths += sorted((run / 'code_snapshots').glob('*.py'))
    final = {}
    for case in ['control', 'stage_pulse', 'timestep_check']:
        for name in ['routing.json', 'summary.json', 'final.npz', 'configuration.json']:
            input_paths.append(run / case / name)
        if case != 'timestep_check':
            routing = json.loads((run / case / 'routing.json').read_text())
            input_paths += [run / case / s['file'] for s in routing['snapshots']]
            with np.load(run / case / 'final.npz') as a: final[case] = {k: a[k] for k in a.files}
    original_hashes = {str(path.relative_to(ROOT)): sha(path) for path in input_paths}
    code_verification = {}
    for name, expected in meta['executed_code_sha256'].items():
        saved = run / 'code_snapshots' / Path(name).name
        code_verification[name] = {'snapshot_matches_run_manifest': sha(saved) == expected,
                                   'current_matches_run_manifest': sha(ROOT / name) == expected}
        if not code_verification[name]['snapshot_matches_run_manifest']:
            raise ValueError('Executed code snapshot does not match manifest: ' + name)
    sources = []
    for name in ['assets/private/humanum_danish_edna/dtm_angkor_center.tif',
                 'assets/private/water_system/hydraulics_gpu/terrain.tif']:
        with rasterio.open(ROOT / name) as src:
            window = from_bounds(*meta['bounds_utm_m'], src.transform).round_offsets().round_lengths()
            crop = src.read(1, window=window)
            if crop.shape != z.shape or not np.array_equal(crop, z):
                raise ValueError('Saved terrain differs from source crop: ' + name)
            sources.append({'path': name, 'crop_exact_equal': True, 'crop_sha256': hashlib.sha256(crop.tobytes()).hexdigest(),
                            'crs': str(src.crs), 'resolution_m': list(src.res), 'tags': src.tags()})
    source_canal, features = feature_masks(meta, z, tf)
    write_csv(out / 'mapped_features_in_crop.csv', features)
    moatrow = max(int(np.nonzero(d['labels'] == 1)[0].min()), 1)
    rr = np.arange(z.shape[0])[:, None]
    reference = np.broadcast_to(meta['outlet_stage_m'] + (meta['north_stage_m'] - meta['outlet_stage_m']) *
                                np.clip(1 - rr / moatrow, 0, 1), z.shape)
    routes, paths, targets = static_routes(z, d['source_indices'], d['conduit'], d['labels'], d['north'],
                                          np.r_[d['east'], d['south']], reference, out, tf, d['initial_depth'], final)
    primary = next(r for r in routes if r['restriction'] == 'all_native_cells' and r['target'] == 'moat')
    face_records, stages, maps = snapshots_audit(run, z, d, targets, paths[('all_native_cells', 'moat')], out)
    flux_records, sections, flux_paths = final_flux_audit(z, d, targets, final, out, tf)
    gauges, budgets, hydro = gauge_audit(run, out)
    profile = profiles(z, source_canal, d['initial_depth'], final, reference, out)
    plot_maps(z, d, paths, flux_paths, maps, out)
    route_rows = list(path_records(paths[('all_native_cells', 'moat')], z, tf, d['initial_depth'], final, reference))
    plot_profiles(profile, route_rows, meta, stages, hydro, sections, out)
    plot_crest(z, source_canal, final, paths[('all_native_cells', 'moat')], primary, out)
    final_regions = {case: next(r for r in face_records if r['case'] == case and r['time_s'] == 3600 and r['face_depth_threshold_m'] == 1e-6) for case in final}
    summary = {'created_utc': datetime.now(timezone.utc).isoformat(), 'run': str(run.relative_to(ROOT)),
               'terrain_sources': sources, 'run_input_sha256': original_hashes,
               'executed_code_verification': code_verification,
               'north_stage_m': meta['north_stage_m'], 'outlet_stage_m': meta['outlet_stage_m'],
               'moat_polygon_fraction_in_crop': meta['moat_polygon_fraction_in_crop'],
               'primary_moat_route': primary,
               'crest_above_baseline_north_m': primary['spill_elevation_m'] - meta['north_stage_m'],
               'pulse_peak_above_crest_m': meta['north_stage_m'] + .15 - primary['spill_elevation_m'],
               'final_source_regions': final_regions, 'static_routes': routes,
               'face_connectivity': face_records, 'saved_stages': stages,
               'final_signed_flux_connectivity': flux_records, 'measured_gauges': gauges, 'budgets': budgets,
               'features': features,
               'observational_limit': 'Snapshots every 120 s do not exclude brief between-snapshot wetting; final q is one step, not sustained flux history.',
               'bathymetry_status': 'No measured submerged beds or structure inverts in inspected vector fields/TIFF tags. Vertical datum/units and water treatment remain unverified.',
               'next_test': 'Water-only unchanged-geometry continuation at existing pulse peak stage; establish sustained face connectivity and near-steady section balance before tracer.',
               'environment': {'python': platform.python_version(), 'numpy': np.__version__, 'executable': sys.executable},
               'audit_code_sha256': {str(path.relative_to(ROOT)): sha(path) for path in [Path(__file__), ROOT / 'hydraulics/connectivity.py']}}
    write_json(out / 'audit.json', summary)
    make_pdf(out, summary)
    # Assert that even accidental writes to the saved run did not occur.
    for path in input_paths:
        if sha(path) != original_hashes[str(path.relative_to(ROOT))]:
            raise ValueError('Preserved run input was modified during audit: ' + str(path))
    (out / 'README.txt').write_text('Private-derived audit of saved pulse_20261116T111650.\n'
                                  'Read Wet_throughflow_investigation.pdf and audit.json.\n'
                                  'Reproduce with the qmodel environment: python scripts/audit_wet_throughflow.py\n'
                                  'No solver/GPU run is launched. No source terrain or saved states are changed.\n')
    artifacts = {path.name: sha(path) for path in sorted(out.iterdir()) if path.is_file() and path.name != 'artifact_sha256.json'}
    write_json(out / 'artifact_sha256.json', artifacts)
    print(json.dumps({'output': str(out), 'saddle_m': primary['spill_elevation_m'], 'artifacts': len(artifacts)}, indent=2))


if __name__ == '__main__':
    main()
