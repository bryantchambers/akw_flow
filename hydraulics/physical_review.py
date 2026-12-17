"""Private annotations only. No solver, geometry mutation, or legacy ledger calls."""
import copy
import csv
import io
import fcntl
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
from pyproj import CRS, Transformer
from shapely.geometry import LineString
from .water_case import case_directory

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / 'assets/private/physical_boundary_review/reviews.json'
SEEDS = ROOT / 'configs/physical_boundary_review_seeds.json'
LOCK = threading.RLock()
TYPES = {'bank_crest_sill', 'inlet_face', 'outlet_face', 'channel_storage_contact', 'crossing_gap',
         'outer_nodata_boundary', 'stage_assumption', 'bathymetry_assumption'}
STATUSES = {'unreviewed', 'unresolved', 'reviewed_hypothesis', 'observation'}
PRIORITIES = {
    'P1': ('Define before first throughflow test', 0),
    'U': ('Triage: establish relevance to chosen route', 1),
    'P2': ('Check before interpreting residence times or hotspots', 2),
    'P3': ('Can defer for the stated model scope', 3),
}
RELATIONS = {'unknown', 'on_route', 'connected_storage', 'outside_scope'}


def ranking(candidate, record=None):
    """Work-order suggestions, never computed hydraulic importance or approval."""
    triage = (record or {}).get('triage', {})
    relation = triage.get('route_relation', 'unknown')
    priority = triage.get('priority', 'suggested')
    basis = 'Suggested work order; relevance requires review'
    reason = 'Establish whether this candidate controls the chosen inlet-to-receiver route or its exchanging storage.'
    if priority in PRIORITIES:
        reason = triage['reason']; basis = 'Reviewer assigned for the stated scope'
    elif candidate['id'] == 'seed:pulse-saddle-20261116':
        priority = 'P1'
        reason = 'Known dry break in the pulse crop: review its identity and test sustained supply before repeating the tracer test.'
    elif candidate['candidate_type'] == 'stage_assumption':
        priority = 'P1'
        reason = 'Define inlet supply, receiving outlet and initial/downstream stages for the first bounded test; assumptions may be explicit scenarios.'
    elif candidate['candidate_type'] == 'bathymetry_assumption':
        priority = 'P1'
        reason = 'Identify known terrain versus assumed channel/storage bed and datum; define sensitivity bounds. Complete field bathymetry is not required for an exploratory run.'
    elif relation == 'on_route':
        priority = 'P1'
        reason = 'Reviewer places this feature on the chosen route; determine opening/crest and boundary role before testing throughflow.'
    elif relation == 'connected_storage':
        priority = 'P2'
        reason = 'Exchanging storage may affect retention, dilution and residence times even when outside the main throughflow route.'
    elif relation == 'outside_scope':
        priority = 'P3'
        reason = 'Reviewer places this outside the stated scope; revisit if flood extent, connections or the research question changes.'
    else:
        priority = 'U'
    return {'priority': priority, 'order': PRIORITIES[priority][1], 'when_needed': PRIORITIES[priority][0],
            'reason': reason, 'basis': basis, 'route_relation': relation,
            'scope': triage.get('scope', 'First bounded throughflow / pulse-routing study')}


def ranked(candidates, records):
    result = [{**c, 'ranking': ranking(c, records.get(c['id']))} for c in candidates]
    return sorted(result, key=lambda c: (c['ranking']['order'], c['title'].lower(), c['id']))
COVERAGE = ('Bounded curated/manual queue plus viewport mapped contacts; not an exhaustive boundary inventory. '
            'Mapped contacts, static terrain, wet connectivity and signed discharge are different evidence. '
            'Review claims do not validate terrain, structures, historical phase or predictions. '
            'No review operation changes terrain, configuration or a run. Reviewer identity is self-reported.')


class Conflict(ValueError):
    """Optimistic concurrency or source identity conflict (HTTP 409)."""


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def file_identity(path, content=False):
    s = path.stat()
    result = {'name': path.name, 'size': s.st_size, 'mtime_ns': s.st_mtime_ns,
              'identity_method': 'file_state_not_content_hash'}
    if content:
        result.update(sha256=hashlib.sha256(path.read_bytes()).hexdigest(), identity_method='sha256')
    return result


def coordinates(value):
    if not isinstance(value, list) or len(value) != 2 or not all(type(v) in (int, float) and math.isfinite(v) for v in value):
        raise ValueError('Expected two finite WGS84 coordinates')
    if not -180 <= value[0] <= 180 or not -85 <= value[1] <= 85:
        raise ValueError('Coordinates outside WGS84 map range')
    return list(map(float, value))


def bounds_valid(bounds):
    if not isinstance(bounds, list) or len(bounds) != 4:
        raise ValueError('Viewport bounds required: west,south,east,north')
    w, s = coordinates(bounds[:2]); e, n = coordinates(bounds[2:])
    if not w < e or not s < n:
        raise ValueError('Viewport bounds must be ordered')
    return w, s, e, n


def geometry(value, kind):
    if value is None:
        if kind not in ('stage_assumption', 'bathymetry_assumption'):
            raise ValueError('Spatial candidate requires a Point')
        return None
    if kind in ('stage_assumption', 'bathymetry_assumption'):
        raise ValueError('Assumptions are independent non-spatial records')
    if not isinstance(value, dict) or value.get('type') != 'Point':
        raise ValueError('Only GeoJSON Point geometry is supported')
    return {'type': 'Point', 'coordinates': coordinates(value.get('coordinates'))}


def text(value, name, limit=4000):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError('Invalid or excessive ' + name)
    return value.strip()


def seed_candidates():
    catalog = json.loads(SEEDS.read_text()); version = file_identity(SEEDS, True)['sha256']
    result = []
    for definition in catalog['candidates']:
        c = copy.deepcopy(definition)
        refs = [{'logical_source': 'seed_catalog', 'source_id': c.pop('source_id'), 'version': version,
                 'geometry_sha256': digest(c['geometry'])}]
        for ref in c.pop('references', []):
            path = ROOT / ref
            refs.append({'logical_source': 'pulse_audit', 'citation': ref,
                         'identity': file_identity(path, True) if path.exists() else None})
        c.update(origin='seed', source_refs=refs)
        result.append(c)
    return result


def port_candidates(bounds, case, limit=500):
    """Use cached mapped feature boxes, never a native-grid scan. Bound response."""
    from . import water_network_view as network
    model, folder = network.scope(case)
    path = folder / 'ports.geojson'
    _, features = network.load(str(path), path.stat().st_mtime_ns)
    version = file_identity(path, True)['sha256']
    w, s, e, n = bounds
    matches = [(str(f['properties']['id']), f) for (a, b, c, d), f in features
               if a <= e and c >= w and b <= n and d >= s]
    matches.sort(key=lambda item: item[0])
    result = []
    if type(limit) is not int or not 1 <= limit <= 20000:
        raise ValueError('Contact limit must be 1..20000')
    for identifier, feature in matches[:limit]:
        g = geometry(feature['geometry'], 'channel_storage_contact')
        result.append({'id': 'port:' + version[:16] + ':' + identifier, 'title': 'Mapped contact ' + identifier,
                       'candidate_type': 'channel_storage_contact', 'origin': 'mapped_port', 'geometry': g,
                       'mapped_attributes': {k: feature['properties'].get(k) for k in ('storage_id', 'source_conduit_id', 'reach_id', 'contact_length_m', 'terrain_sample_m')},
                       'note': 'Mapped contact only; no surveyed crest, gate, wet path or flow inferred.',
                       'source_refs': [{'logical_source': 'native_ports', 'source_id': identifier,
                                        'version': version, 'case': model.name, 'geometry_sha256': digest(g)}]})
    return result, len(matches) > limit


@contextmanager
def store_lock():
    with LOCK:
        STORE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(STORE.parent, 0o700)
        fd = os.open(str(STORE.with_suffix('.lock')), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def _read():
    return json.loads(STORE.read_text()) if STORE.exists() else {'schema_version': 1, 'revision': 0, 'records': {}, 'history': []}


def state():
    with store_lock():
        result = _read()
    result['evidence_status'] = evidence_status(result['records'])
    result['coverage'] = COVERAGE
    return result


def evidence_status(records):
    """Report staleness separately; never rewrite a stored claim or its provenance."""
    contexts = {}; sources = {}; seeds = {c['id']: c for c in seed_candidates()}; result = {}
    for identifier, record in records.items():
        stored = record['context']; key = (stored.get('case'), stored.get('snapshot')); reasons = []
        if key not in contexts:
            try: contexts[key] = case_context(*key)
            except (FileNotFoundError, ValueError, OSError, KeyError): contexts[key] = None
        current = contexts[key]
        if current is None: reasons.append('Stored case unavailable')
        elif any(stored.get(k) != current[k] for k in current): reasons.append('Stored case/terrain/manifest evidence changed')
        if record['origin'] == 'seed':
            if identifier not in seeds or record['source_refs'] != seeds[identifier]['source_refs']:
                reasons.append('Seed or referenced audit changed/unavailable')
        elif record['origin'] == 'mapped_port':
            case = record['source_refs'][0].get('case')
            if case not in sources:
                try:
                    from .water_network_view import scope
                    _, folder = scope(case); sources[case] = file_identity(folder / 'ports.geojson', True)['sha256']
                except (OSError, ValueError, KeyError): sources[case] = None
            if sources[case] != record['source_refs'][0].get('version'):
                reasons.append('Mapped port source changed/unavailable')
        result[identifier] = {'stale': bool(reasons), 'reasons': reasons}
    return result


def candidates(bounds, case=None):
    b = bounds_valid(bounds); directory = case_directory(case)
    saved = state(); points = {}; assumptions = []
    for c in seed_candidates():
        if c['geometry'] is None:
            assumptions.append(c)
        else:
            points[c['id']] = c
    warnings = []
    try:
        ports, truncated = port_candidates(b, directory.name)
        points.update({c['id']: c for c in ports})
    except (FileNotFoundError, KeyError, OSError, ValueError):
        truncated = False
        warnings.append('Mapped native ports unavailable for this case; saved candidates remain inspectable.')
    for identifier, record in saved['records'].items():
        c = {k: copy.deepcopy(record[k]) for k in ('id', 'title', 'candidate_type', 'origin', 'geometry', 'source_refs')}
        c['saved_status'] = record['status']
        if c['geometry'] is None:
            if identifier not in {x['id'] for x in assumptions}: assumptions.append(c)
        else:
            if c['origin'] == 'mapped_port':
                c['note'] = 'Saved mapped contact source retained; selected-case flow is independent context.'
                points[identifier] = c
            else:
                points.setdefault(identifier, c)
    w, s, e, n = b
    visible = [c for c in points.values() if w <= c['geometry']['coordinates'][0] <= e and s <= c['geometry']['coordinates'][1] <= n]
    visible = ranked(visible, saved['records'])
    return {'schema_version': 1, 'case': directory.name, 'candidates': visible[:500],
            'assumptions': ranked(assumptions, saved['records']),
            'priorities': ranked([c for c in seed_candidates() if c['geometry'] is not None], saved['records']),
            'truncated': truncated or len(visible) > 500, 'maximum': 500, 'warnings': warnings,
            'coverage': COVERAGE, 'revision': saved['revision'], 'seed_sha256': file_identity(SEEDS, True)['sha256']}


def case_context(case=None, snapshot='final'):
    if snapshot not in ('initial', 'final'):
        raise ValueError('Unknown snapshot')
    directory = case_directory(case)
    manifest = json.loads((directory / 'manifest.json').read_text())
    if snapshot == 'final' and manifest.get('status') != 'complete':
        raise FileNotFoundError('Final case output is incomplete')
    return {'case': directory.name, 'snapshot': snapshot,
            'time_s': next((s.get('time_s') for s in manifest.get('snapshots', []) if s.get('key') == snapshot), None),
            'terrain_identity': file_identity(directory / 'terrain.tif'),
            'manifest_identity': file_identity(directory / 'manifest.json', True)}


def profile(request):
    guide = request.get('coordinates')
    if not isinstance(guide, list) or not 2 <= len(guide) <= 100:
        raise ValueError('Transect requires 2..100 WGS84 vertices')
    guide = [coordinates(p) for p in guide]
    context = case_context(request.get('case'), request.get('snapshot', 'final'))
    directory = case_directory(context['case'])
    with rasterio.open(directory / 'terrain.tif') as src:
        if not src.crs or not src.crs.is_projected or not all(a.unit_name.lower() in ('metre', 'meter') for a in CRS.from_user_input(src.crs).axis_info):
            raise ValueError('Selected terrain must use a projected metre CRS')
        toxy = Transformer.from_crs(4326, src.crs, always_xy=True)
        togeo = Transformer.from_crs(src.crs, 4326, always_xy=True)
        projected = [toxy.transform(*p) for p in guide]
        if not all(math.isfinite(v) for point in projected for v in point):
            raise ValueError('Transect cannot be transformed into selected terrain CRS')
        line = LineString(projected)
        if not math.isfinite(line.length) or not .5 <= line.length <= 2000:
            raise ValueError('Transect length must be 0.5..2000 m')
        spacing = min(abs(v) for v in src.res)
        count = min(4096, max(2, math.ceil(line.length / spacing) + 1))
        stations = np.linspace(0, line.length, count)
        points = [line.interpolate(float(s)) for s in stations]
        xy = [(p.x, p.y) for p in points]
        elevations = []
        for (x, y), sample in zip(xy, src.sample(xy, masked=True)):
            v = float(sample[0]) if not np.ma.is_masked(sample[0]) else float('nan')
            inside = src.bounds.left <= x < src.bounds.right and src.bounds.bottom < y <= src.bounds.top
            elevations.append(v if inside and math.isfinite(v) and v != src.nodata else None)
        terrain = {'crs': src.crs.to_string(), 'resolution_m': list(src.res), 'transform': list(src.transform),
                   'units': 'metres provisionally assumed', 'vertical_datum': 'unverified'}
    context['profile_geometry'] = guide
    return {'context': context, 'terrain': terrain, 'coordinates': guide, 'length_m': line.length,
            'station_m': stations.tolist(), 'elevation_m': elevations,
            'coordinates_lonlat': [list(togeo.transform(x, y)) for x, y in xy],
            'sample_spacing_m': line.length / (count - 1),
            'valid_fraction': sum(v is not None for v in elevations) / count,
            'interpretation': 'Direction arbitrary. Gaps preserve NoData/outside coverage. Terrain surface is not surveyed bed; datum unverified.'}


def _canonical(candidate, context):
    origin = candidate.get('origin'); identifier = candidate.get('id')
    if origin == 'seed':
        canonical = next((c for c in seed_candidates() if c['id'] == identifier), None)
        if canonical is None: raise ValueError('Unknown seed')
    elif origin == 'mapped_port':
        g = geometry(candidate.get('geometry'), 'channel_storage_contact'); x, y = g['coordinates']
        refs = candidate.get('source_refs')
        if not isinstance(refs, list) or not refs or not isinstance(refs[0], dict):
            raise ValueError('Mapped port source reference required')
        source_case = refs[0].get('case')
        if not isinstance(source_case, str): raise ValueError('Mapped port source case required')
        ports, _ = port_candidates((x - 1e-8, y - 1e-8, x + 1e-8, y + 1e-8), source_case)
        canonical = next((c for c in ports if c['id'] == identifier), None)
        if canonical is None: raise Conflict('Mapped source changed or disappeared; retain old record and inspect again')
    elif origin == 'user':
        if not isinstance(identifier, str) or not re.fullmatch(r'user:[0-9a-f-]{36}', identifier):
            raise ValueError('Manual candidate ID must be user:<UUID>')
        try: uuid.UUID(identifier[5:])
        except ValueError: raise ValueError('Invalid candidate UUID')
        kind = candidate.get('candidate_type')
        if kind not in TYPES: raise ValueError('Unknown candidate type')
        g = geometry(candidate.get('geometry'), kind)
        canonical = {'id': identifier, 'origin': origin, 'candidate_type': kind, 'geometry': g,
                     'title': text(candidate.get('title', kind), 'title', 160),
                     'source_refs': [{'logical_source': 'manual_annotation', 'source_id': identifier,
                                      'geometry_sha256': digest(g)}]}
    else:
        raise ValueError('Unknown candidate origin')
    for key in ('geometry', 'source_refs', 'candidate_type'):
        if candidate.get(key) != canonical[key]:
            raise Conflict('Candidate source/geometry changed; reload and inspect before saving')
    return canonical


def _atomic_write(data):
    fd, name = tempfile.mkstemp(prefix='.review-', suffix='.json', dir=STORE.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream, indent=2, allow_nan=False); stream.write('\n')
            stream.flush(); os.fsync(stream.fileno())
        os.replace(name, STORE)
        directory_fd = os.open(STORE.parent, os.O_RDONLY)
        try: os.fsync(directory_fd)
        finally: os.close(directory_fd)
    finally:
        if os.path.exists(name): os.unlink(name)


def save(request):
    if not isinstance(request, dict) or not isinstance(request.get('record'), dict):
        raise ValueError('Review record object required')
    submitted = request['record']; supplied = submitted.get('context')
    if not isinstance(supplied, dict): raise ValueError('Inspected case context required')
    current = case_context(supplied.get('case'), supplied.get('snapshot'))
    for key in current:
        if supplied.get(key) != current[key]: raise Conflict('Case evidence changed; inspect the selected case again')
    canonical = _canonical(submitted, current)
    record = {k: copy.deepcopy(canonical[k]) for k in ('id', 'title', 'candidate_type', 'origin', 'geometry', 'source_refs')}
    for key in ('interpretation', 'uncertainty', 'next_action', 'reviewer'):
        record[key] = text(submitted.get(key, ''), key, 200 if key == 'reviewer' else 4000)
    evidence = submitted.get('evidence', [])
    if not isinstance(evidence, list) or len(evidence) > 20: raise ValueError('Evidence must be an array with at most 20 entries')
    record['evidence'] = []
    for entry in evidence:
        if not isinstance(entry, dict): raise ValueError('Evidence needs text and reference')
        record['evidence'].append({'text': text(entry.get('text', ''), 'evidence text'),
                                   'reference': text(entry.get('reference', ''), 'evidence reference', 1000)})
    triage = submitted.get('triage')
    if triage is not None:
        if not isinstance(triage, dict): raise ValueError('Invalid work-order classification')
        priority = triage.get('priority', 'suggested')
        relation = triage.get('route_relation', 'unknown')
        if priority not in {*PRIORITIES, 'suggested'} or relation not in RELATIONS:
            raise ValueError('Unknown review priority or route relation')
        reason = text(triage.get('reason', ''), 'priority rationale')
        scope = text(triage.get('scope', ''), 'review scope', 500)
        if (priority != 'suggested' or relation != 'unknown') and (not reason or not scope):
            raise ValueError('Assigned priority/route relation requires a rationale and scope')
        record['triage'] = {'priority': priority, 'route_relation': relation, 'reason': reason, 'scope': scope}
    status = submitted.get('status')
    if status not in STATUSES: raise ValueError('Unknown review status')
    has_evidence = any(e['text'] and e['reference'] for e in record['evidence'])
    if status in ('observation', 'reviewed_hypothesis') and (not has_evidence or not record['interpretation']):
        raise ValueError('Observation/hypothesis requires interpretation and concrete evidence reference')
    if status == 'reviewed_hypothesis' and not record['uncertainty']:
        raise ValueError('Reviewed hypothesis requires uncertainty')
    if status == 'unresolved' and not record['next_action']:
        raise ValueError('Unresolved review requires a next action')
    if not record['reviewer']: raise ValueError('Self-reported reviewer required')
    current['profile_geometry'] = None
    if supplied.get('profile_geometry') is not None:
        guide = supplied['profile_geometry']
        if not isinstance(guide, list) or not 2 <= len(guide) <= 100: raise ValueError('Invalid profile geometry')
        current['profile_geometry'] = [coordinates(p) for p in guide]
    faces = supplied.get('face_ids', [])
    if not isinstance(faces, list) or len(faces) > 50 or not all(isinstance(f, str) and len(f) <= 100 for f in faces):
        raise ValueError('Invalid inspected face IDs')
    current['face_ids'] = faces
    record.update(status=status, context=current, updated_utc=utc())
    with store_lock():
        data = _read()
        if case_context(current['case'], current['snapshot']) != {k: current[k] for k in ('case', 'snapshot', 'time_s', 'terrain_identity', 'manifest_identity')}:
            raise Conflict('Case evidence changed during save; inspect again')
        if type(request.get('expected_revision')) is not int or request['expected_revision'] != data['revision']:
            raise Conflict('Review revision changed; reload before saving; your form has been retained')
        before = data['records'].get(record['id'])
        # A model-team assessment must not discard returned field evidence.
        if before and 'expert_responses' in before:
            record['expert_responses'] = copy.deepcopy(before['expert_responses'])
        if triage is None and before and 'triage' in before:
            record['triage'] = copy.deepcopy(before['triage'])
        if before and any(before[k] != record[k] for k in ('origin', 'candidate_type', 'geometry', 'source_refs')):
            raise Conflict('Candidate identity is immutable; create a new candidate for changed geometry/source')
        data['revision'] += 1; data['records'][record['id']] = record
        data['history'].append({'revision': data['revision'], 'timestamp_utc': record['updated_utc'],
                                'id': record['id'], 'before': before, 'after': copy.deepcopy(record)})
        _atomic_write(data)
    return data


def export():
    result = state()
    result.update(export_version=1, generated_utc=utc(), source_catalog_identity=file_identity(SEEDS, True))
    return result


def review_tables(bounds, case=None, snapshot='final', extent='survey'):
    """Flat worklist: viewport contacts plus ALL saved and curated candidates.

    Includes unreviewed items, unlike the separate JSON history export. Saved
    reviews keep their original evidence context even when another case is selected.
    """
    if extent not in ('survey', 'viewport'):
        raise ValueError('Export extent must be survey or viewport')
    # Retry once if a concurrent reviewer changes the ledger during assembly.
    for _ in range(2):
        saved = state(); catalog = candidates(bounds, case)
        if catalog['revision'] == saved['revision']: break
    else:
        raise Conflict('Review list changed during export; retry')
    selected_context = case_context(case, snapshot)
    if extent == 'survey':
        # Read the existing mapped-contact inventory, not hydraulic raster cells.
        with rasterio.open(case_directory(case) / 'terrain.tif') as src:
            togeo = Transformer.from_crs(src.crs, 4326, always_xy=True)
            xy = [togeo.transform(x, y) for x in (src.bounds.left, src.bounds.right)
                  for y in (src.bounds.bottom, src.bounds.top)]
        survey_bounds = (min(p[0] for p in xy), min(p[1] for p in xy),
                         max(p[0] for p in xy), max(p[1] for p in xy))
        try:
            contacts, truncated = port_candidates(survey_bounds, selected_context['case'], limit=20000)
            catalog['candidates'] = contacts
            catalog['truncated'] = truncated
        except (FileNotFoundError, OSError, KeyError, ValueError):
            raise ValueError('Complete mapped-contact export unavailable for this case; choose viewport export or inspect the source inventory')
    items = {c['id']: c for c in [*seed_candidates(), *catalog['candidates'], *catalog['assumptions']]}
    # Retain stored source identity for reviewed records, including unavailable sources.
    for identifier, record in saved['records'].items():
        items[identifier] = {**items.get(identifier, {}), **record}
    generated = utc()
    columns = ['Work group', 'Review phase', 'Needed before first test', 'Item ID', 'Item name',
               'Category', 'Route relation', 'Review status', 'Priority basis', 'Priority rationale',
               'Next action', 'Study scope', 'Longitude', 'Latitude', 'Channel ID', 'Storage ID',
               'Reach ID', 'Contact length (m)', 'Terrain sample (m)', 'Interpretation', 'Uncertainty',
               'Reviewer', 'Last reviewed UTC', 'Evidence stale', 'Reviewed case', 'Reviewed snapshot', 'Reviewed time (s)']
    tables = {
        'Review items': {'columns': columns, 'rows': []},
        'Evidence': {'columns': ['Item ID', 'Evidence number', 'Description', 'Reference'], 'rows': []},
        'Sources': {'columns': ['Item ID', 'Source number', 'Source kind', 'Source ID', 'Source version',
                               'Geometry SHA256', 'Citation', 'File name', 'File size (bytes)',
                               'File mtime (ns)', 'File SHA256'], 'rows': []},
        'Notes': {'columns': ['Item ID', 'Note type', 'Note'], 'rows': []},
        'Metadata': {'columns': ['Property', 'Value'], 'rows': [
            ['Schema version', 2], ['Selected case', selected_context['case']], ['Selected snapshot', snapshot],
            ['Ledger revision', saved['revision']], ['Exported UTC', generated], ['Contact extent', extent],
            ['Contacts truncated', catalog['truncated']], ['Coverage complete', False],
            ['Coverage note', 'Existing mapped contacts plus curated and saved items; crossings/inlets/outlets are not an exhaustive inventory.'],
            ['Sort rule', 'Work group ascending, then Item name and Item ID for display only. Items within a group are tied.'],
            ['Ranking meaning', 'Suggested review sequence, not a measured hydraulic importance score.'],
            ['Editing', 'Spreadsheet edits are offline notes. Save final decisions in the dashboard; no import is implemented.'],
            ['Geometry', 'Longitude and latitude are separate numeric WGS84 fields. Blank for non-spatial assumptions.'],
            ['Terrain sample', 'Present terrain elevation, not surveyed bed or outlet crest; datum and units remain provisional.'],
            ['Current versus reviewed', 'Selected case is export context; reviewed case/snapshot remain the original saved evidence context.'],
            ['Group 1', 'Resolve controls and assumptions needed for the first throughflow test.'],
            ['Group 2', 'Triage: establish whether the item affects the chosen route.'],
            ['Group 3', 'Review before interpreting residence times and contaminant hotspots.'],
            ['Group 4', 'Defer for a documented model scope; reconsider when scope or scenario changes.']
        ]}
    }
    phases = {'P1': 'First-test controls', 'U': 'Determine relevance', 'P2': 'Interpretation checks', 'P3': 'Deferred'}
    required = {'P1': 'Yes', 'U': 'Unknown', 'P2': 'No', 'P3': 'No'}
    actions = {
        'bank_crest_sill': 'Inspect ridge or sill and any opening.',
        'inlet_face': 'Identify inlet location and water supply.',
        'outlet_face': 'Identify receiver and downstream control.',
        'channel_storage_contact': 'Determine whether this contact affects the chosen route.',
        'crossing_gap': 'Check whether a crossing passes or blocks water.',
        'outer_nodata_boundary': 'Check the model boundary condition at this location.',
        'stage_assumption': 'Define inlet, outlet and initial water-level scenarios.',
        'bathymetry_assumption': 'Define known bed data and assumed bed-depth scenarios.'
    }
    for c in ranked(list(items.values()), saved['records']):
        record = saved['records'].get(c['id'], {}); rank = c['ranking']; key = c['id']
        context = record.get('context', {}); stale = saved['evidence_status'].get(key, {})
        xy = c['geometry']['coordinates'] if c.get('geometry') else [None, None]
        attrs = c.get('mapped_attributes', {})
        row = [rank['order'] + 1, phases[rank['priority']], required[rank['priority']], key, c['title'],
               c['candidate_type'].replace('_', ' '), rank['route_relation'].replace('_', ' '),
               record.get('status', 'unreviewed').replace('_', ' '),
               'Reviewer' if rank['basis'].startswith('Reviewer') else 'Suggested', rank['reason'],
               record.get('next_action') or actions.get(c['candidate_type'], 'Determine review action.'), rank['scope'],
               *xy, attrs.get('source_conduit_id'), attrs.get('storage_id'), attrs.get('reach_id'),
               attrs.get('contact_length_m'), attrs.get('terrain_sample_m'),
               record.get('interpretation', ''), record.get('uncertainty', ''), record.get('reviewer', ''),
               record.get('updated_utc'), stale.get('stale') if record else None,
               context.get('case'), context.get('snapshot'), context.get('time_s')]
        tables['Review items']['rows'].append(row)
        for number, evidence in enumerate(record.get('evidence', []), 1):
            tables['Evidence']['rows'].append([key, number, evidence['text'], evidence['reference']])
        for number, ref in enumerate(c['source_refs'], 1):
            identity = ref.get('identity') or {}
            tables['Sources']['rows'].append([key, number, ref.get('logical_source'), ref.get('source_id'),
                ref.get('version'), ref.get('geometry_sha256'), ref.get('citation'), identity.get('name'),
                identity.get('size'), identity.get('mtime_ns'), identity.get('sha256')])
        if c.get('note'):
            tables['Notes']['rows'].append([key, 'Candidate context', c['note']])
        for reason in stale.get('reasons', []):
            tables['Notes']['rows'].append([key, 'Stale evidence', reason])
    return tables


def table_tsv(table):
    output = io.StringIO(newline='')
    writer = csv.writer(output, delimiter='\t', lineterminator='\r\n')
    writer.writerow(table['columns'])
    for row in table['rows']:
        values = []
        for value in row:
            if value is None: value = ''
            elif isinstance(value, str):
                value = ' '.join(value.replace('\t', ' ').splitlines()).strip()
                if value.startswith(('=', '+', '-', '@')): value = "'" + value
            values.append(value)
        writer.writerow(values)
    return '\ufeff' + output.getvalue()


def review_list_tsv(bounds, case=None, snapshot='final', extent='survey'):
    return table_tsv(review_tables(bounds, case, snapshot, extent)['Review items'])


def review_workbook(tables):
    """Typed spreadsheet tables with separate evidence/source rows; no merged cells."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.table import Table, TableStyleInfo
    from openpyxl.utils import get_column_letter
    workbook = Workbook(); workbook.remove(workbook.active)
    for index, (name, table) in enumerate(tables.items(), 1):
        sheet = workbook.create_sheet(name); sheet.append(table['columns'])
        for row in table['rows']:
            sheet.append(row)
            for c in sheet[sheet.max_row]:
                if isinstance(c.value, str): c.data_type = 's'
        sheet.freeze_panes = 'F2' if name == 'Review items' else 'B2'
        sheet.sheet_view.showGridLines = False
        for cell in sheet[1]:
            cell.fill = PatternFill('solid', fgColor='244B43'); cell.font = Font(color='FFFFFF', bold=True)
            cell.alignment = Alignment(wrap_text=True, vertical='top')
        sheet.row_dimensions[1].height = 32
        for col, header in enumerate(table['columns'], 1):
            width = 18
            if header.endswith('ID') or header == 'Reference': width = 29
            if header in ('Item name', 'Priority rationale', 'Interpretation', 'Uncertainty', 'Next action', 'Description', 'Note', 'Value'): width = 48
            sheet.column_dimensions[get_column_letter(col)].width = width
            for cell in list(sheet.columns)[col-1][1:]:
                cell.alignment = Alignment(wrap_text=True, vertical='top')
                if header in ('Longitude', 'Latitude'): cell.number_format = '0.000000'
                elif header in ('Contact length (m)', 'Terrain sample (m)'): cell.number_format = '0.000'
        sheet.auto_filter.ref = sheet.dimensions
        if table['rows']:
            excel_table = Table(displayName='ReviewTable' + str(index), ref=sheet.dimensions)
            excel_table.tableStyleInfo = TableStyleInfo(name='TableStyleMedium2', showRowStripes=True)
            sheet.add_table(excel_table)
    buffer = io.BytesIO(); workbook.save(buffer); return buffer.getvalue()


def review_tsv_bundle(tables):
    import zipfile
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, table in tables.items():
            archive.writestr(name.lower().replace(' ', '_') + '.tsv', table_tsv(table).encode('utf-8'))
    return buffer.getvalue()


def draft(request):
    """Prepare canonical manual candidate; no persistence until explicit save."""
    kind = request.get('candidate_type')
    if kind not in TYPES: raise ValueError('Unknown candidate type')
    g = geometry(request.get('geometry'), kind)
    identifier = 'user:' + str(uuid.uuid4())
    return {'id': identifier, 'title': text(request.get('title', kind.replace('_', ' ')), 'title', 160),
            'origin': 'user', 'candidate_type': kind, 'geometry': g,
            'source_refs': [{'logical_source': 'manual_annotation', 'source_id': identifier, 'geometry_sha256': digest(g)}],
            'note': 'Reviewer-created candidate; no automated physical interpretation.'}
