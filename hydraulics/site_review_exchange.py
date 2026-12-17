"""Email review workbooks and atomic, preview-first imports of expert responses.

No input workbook can change model terrain, forcing, geometry or run results.
Packet manifests remain private and are the authority for item/source identities.
"""
import copy
import io
import json
import math
import re
import zipfile
from datetime import date, datetime
from pathlib import Path
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill, Protection
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.utils import get_column_letter
from . import physical_review as review

PACKETS = review.ROOT / 'assets/private/physical_boundary_review/packets'
FIELDS = {
    'Submit response': ['Pending', 'Ready'],
    'Reviewer': None, 'Review date': None,
    'Evidence basis': ['Site visit', 'Imagery', 'Survey', 'Historical record', 'Other', 'Unknown'],
    'Observation date': None,
    'Physical feature': ['Open channel', 'Embankment', 'Road crossing', 'Bridge', 'Culvert', 'Gate',
                         'Weir or sill', 'Blocked or filled channel', 'No visible feature', 'Other', 'Unknown'],
    'Water passage': ['Open', 'Blocked', 'Stage dependent', 'Unknown'],
    'Flow direction': ['Toward storage', 'Away from storage', 'Both directions', 'No flow observed', 'Unknown'],
    'Season described': ['Dry season', 'Wet season', 'Both seasons', 'Unknown'],
    'Confidence': ['High', 'Medium', 'Low', 'Unknown'],
    'Answer 1': None, 'Answer 2': None, 'Answer 3': None, 'Answer 4': None,
    'Opening width (m)': None, 'Water depth (m)': None, 'Bed or invert elevation (m)': None,
    'Bank or crest elevation (m)': None, 'Water surface elevation (m)': None,
    'Elevation datum': None, 'Measurement method': None,
    'Historical relevance': ['Modern', 'Historical', 'Mixed or modified', 'Unknown'],
    'Comments': None, 'Recommended next action': None,
}
SITE_FIELDS = ['Review ID', 'Work group', 'Item', 'Latitude', 'Longitude', 'Channel ID', 'Storage ID',
         'Reach ID', 'PDF file', 'PDF page', 'Item ID', 'Identity token']
FIXED = ['Review ID']
MEASUREMENTS = ['Opening width (m)', 'Water depth (m)', 'Bed or invert elevation (m)',
                'Bank or crest elevation (m)', 'Water surface elevation (m)']


def packet_status():
    pointer = PACKETS / 'latest.json'
    if not pointer.exists(): return {'ready': False, 'message': 'Site-expert packet has not finished verification.'}
    packet_id = json.loads(pointer.read_text())['packet_id']
    if not re.fullmatch(r'site_review_[0-9]{8}T[0-9]{6}', packet_id): raise ValueError('Invalid packet identity')
    manifest = json.loads((PACKETS / packet_id / 'manifest.json').read_text())
    return {'ready': True, 'packet_id': packet_id, 'items': len(manifest['items']),
            'volumes': manifest['volumes'], 'created_utc': manifest['created_utc'],
            'case': manifest['context']['case'], 'time_s': manifest['context']['time_s']}


def packet_file(packet_id, name):
    if not re.fullmatch(r'site_review_[0-9]{8}T[0-9]{6}', packet_id): raise ValueError('Invalid packet identity')
    allowed = {'Angkor_ALL_review_responses.xlsx', 'Angkor_COMPLETE_review_report.pdf', 'Review_index.tsv', 'README.txt', 'EMAIL_DRAFT.txt'}
    manifest = json.loads((PACKETS / packet_id / 'manifest.json').read_text())
    for volume in manifest['volumes']:
        allowed.update({volume['file'], volume['file'].replace('.pdf','_responses.xlsx'),
                        volume['file'].replace('.pdf','.zip')})
    if name not in allowed: raise ValueError('Unknown packet download')
    base = Path(manifest['output_directory']).resolve()
    if not base.is_relative_to((review.ROOT / 'knowledge/Fixed-terrain model/Site expert review').resolve()):
        raise ValueError('Packet output outside allowed review directory')
    path = (base / 'Email packages' / name) if name.endswith('.zip') else base / name
    if not path.is_file(): raise FileNotFoundError('Packet file not ready')
    return path


def questions(candidate):
    if candidate.get('review_questions'):
        return list(candidate['review_questions'])
    kind = candidate['candidate_type']
    if kind == 'stage_assumption':
        return [
            'Where does water enter and leave the proposed study system, and what controls those flows?',
            'What dry-season, wet-season or flood water levels are documented, with date, location and elevation datum?',
            'Which gates, outlets, pumping or upstream diversions change supply or receiving levels?',
            'Which observations describe the modern system, and which are relevant to the historical period being studied?']
    if kind == 'bathymetry_assumption':
        return [
            'What surveys or exposed-bed observations describe channel and storage bottoms, and where do they apply?',
            'What vertical datum, units, acquisition date and accuracy accompany those measurements?',
            'Where could the terrain represent a water surface, interpolation or later infilling rather than the bed?',
            'Which bed-depth ranges or cross-section shapes are defensible hypotheses, and which still require measurement?']
    if kind == 'bank_crest_sill':
        return [
            'What physically crosses the channel here: a sill, embankment, road, deposited material or another feature?',
            'Is there an opening through or around it? Identify its location, form and whether it is blocked.',
            'Under what water levels and seasons can water pass, and in which direction(s)?',
            'What evidence documents the opening, dimensions or elevations, and whether it is modern or historical?']
    if kind == 'inlet_face':
        return [
            'Is this a real water entry to the study area, and where does its upstream supply originate?',
            'What gate, opening, channel or crossing controls supply here, including any blockage or diversion?',
            'Which seasons or water levels produce inflow, reversal or no flow, and what observations document that?',
            'What dated measurements or records describe the inlet dimensions, levels, operation and historical changes?']
    if kind == 'outlet_face':
        return [
            'Is this a real outlet, and which channel, basin or reservoir receives its water?',
            'What crest, opening, gate or downstream water level controls discharge or backwater here?',
            'When does water leave, reverse or stop, and can flooding activate other nearby outlets?',
            'What dated observations or surveys document its dimensions, elevations, operation and historical changes?']
    if kind == 'outer_nodata_boundary':
        return [
            'Does this map boundary cross a real channel, storage area or flood route?',
            'Is the apparent barrier real ground or simply an edge or gap in terrain coverage?',
            'What water transfer occurs across this boundary in dry, wet or flood conditions?',
            'What neighbouring survey, field evidence or water-level record is needed to represent this boundary?']
    return [
        'Is there a real channel-to-storage connection here? If submerged or obscured, state what evidence supports it.',
        'What controls passage here: an open channel, bank, sill, gate, road crossing, culvert or blockage?',
        'When and in which direction(s) does water pass? Does this become isolated storage in any season?',
        'What photographs, measurements or records support its dimensions, elevations and historical relevance?']


def item_token(candidate):
    return review.digest({k: candidate[k] for k in ('id', 'geometry', 'source_refs', 'candidate_type')})


def style_workbook(book):
    """Explicit text heights: do not rely on Excel to autofit generated sheets."""
    starts=book['START HERE'];starts.column_dimensions['A'].width=24;starts.column_dimensions['B'].width=105
    for row in range(2,starts.max_row+1):starts.row_dimensions[row].height=40
    for row in range(2,book['Questions'].max_row+1):book['Questions'].row_dimensions[row].height=46
    book['Questions'].column_dimensions['A'].width=14
    book['Questions'].column_dimensions['B'].width=15
    book['Questions'].column_dimensions['C'].width=95
    sites=book['Sites']
    for i,header in enumerate(SITE_FIELDS,1):
        letter=get_column_letter(i)
        if header in ('Item ID','Identity token'):sites.column_dimensions[letter].hidden=True
        if header in ('Latitude','Longitude'):sites.column_dimensions[letter].width=16
        if header in ('Review ID','Work group','PDF page'):sites.column_dimensions[letter].width=13
        if header=='PDF file':sites.column_dimensions[letter].width=42
    for row in range(2,sites.max_row+1):sites.row_dimensions[row].height=32
    evidence=book['Evidence']
    for column,width in [('A',14),('B',42),('C',75),('D',16),('E',28)]:evidence.column_dimensions[column].width=width
    for row in evidence.iter_rows(min_row=2):
        evidence.row_dimensions[row[0].row].height=42
        for cell in row[1:]:cell.fill=PatternFill('solid',fgColor='FFF2CC')
    responses=book['Responses'];responses.column_dimensions['A'].width=14
    for col,header in enumerate(FIXED+list(FIELDS),1):
        if header in ('Review date','Observation date'):responses.column_dimensions[get_column_letter(col)].width=17
    return book


def build_workbook(manifest, items, path, *, question_set=None):
    """One editable answer row per review ID; questions/evidence are separate tables."""
    alternate = manifest['question_sets'][question_set] if question_set else None
    response_instruction = (
        'Use Answer 1 and Answer 2 in the matching row. A short phrase, a survey reference or Unknown is enough.'
        if alternate else 'Open the PDF at the page listed in Sites. Answer Questions 1-4 in the matching row.'
    )
    book = Workbook(); instructions = book.active; instructions.title = 'START HERE'
    notes = [
        ('Purpose', 'Review physical controls before using the exploratory model to interpret retention or hotspots.'),
        ('Packet ID', manifest['packet_id']), ('Case shown', manifest['context']['case']),
        ('Saved state/time', f"{manifest['context']['snapshot']} / {manifest['context']['time_s']} seconds"),
        ('How to respond', response_instruction),
        ('Ready for import', 'Choose Ready only for rows you wish to return; identify yourself, evidence basis and confidence.'),
        ('Unknown is useful', 'Use Unknown when evidence is insufficient. Leave unmeasured numeric cells blank, never zero as a placeholder.'),
        ('Evidence', 'Add one photo, map or survey reference per Evidence row; use the same Review ID. Email files separately if needed.'),
        ('Coordinates', 'Latitude/longitude are WGS84 decimal degrees, positive east. UTM coordinates are printed in the PDF.'),
        ('Measurements', 'All lengths/depths/elevations are metres. Elevations require a named datum; record measurement method.'),
        ('Dates', 'Use YYYY-MM-DD. Observation date may differ from the date you complete this workbook.'),
        ('Do not alter', 'Keep the Sites identity table and Packet sheet unchanged. Yellow cells are response fields; identity columns are validated on import.'),
        ('Priority', 'Work groups: 1 first-test controls, 2 determine relevance, 3 interpretation checks, 4 deferred. Within groups items are tied.'),
        ('Limits', 'Mapped contacts are candidates. Reference flow is simulated, uncalibrated and not an observed flow path or residence-time estimate.'),
        ('Import', 'Responses are previewed and validated before explicit import. They append to the independent review ledger; no model inputs change.'),
    ]
    for row in [('Topic', 'Instructions'), *notes]: instructions.append(row)
    sheet = book.create_sheet('Responses'); sheet.append(FIXED + list(FIELDS))
    sites = book.create_sheet('Sites'); sites.append(SITE_FIELDS)
    question_sheet = book.create_sheet('Questions'); question_sheet.append(['Review ID', 'Question number', 'Question'])
    evidence = book.create_sheet('Evidence'); evidence.append(['Review ID', 'Reference', 'Description', 'Date', 'Source or author'])
    for c in items:
        xy = c['geometry']['coordinates'] if c.get('geometry') else [None, None]
        attrs = c.get('mapped_attributes', {})
        fixed = [c['review_id'], c['ranking']['order'] + 1, c['title'], xy[1], xy[0],
                 attrs.get('source_conduit_id'), attrs.get('storage_id'), attrs.get('reach_id'),
                 c.get('pdf_file'), c.get('pdf_page'), c['id'], item_token(c)]
        values = {key: None for key in FIELDS}; values['Submit response'] = 'Pending'
        sites.append(fixed)
        sheet.append([c['review_id']] + list(values.values()))
        link_cell = sheet.cell(sheet.max_row, 1)
        link_cell.hyperlink = Hyperlink(ref=link_cell.coordinate,
                                        location=f"'Questions'!A{question_sheet.max_row + 1}")
        sheet.cell(sheet.max_row,1).font = Font(color='0563C1',underline='single')
        prompts = alternate[c['review_id']] if alternate else questions(c)
        for number, question in enumerate(prompts, 1):
            question_sheet.append([c['review_id'], number, question])
        evidence.append([c['review_id'], None, None, None, None])
    packet = book.create_sheet('Packet'); packet.append(['Property', 'Value'])
    for row in [('Packet ID', manifest['packet_id']), ('Schema version', 1), ('Item count', len(items)),
                ('Source digest', manifest['source_digest'])]: packet.append(row)
    if question_set:
        packet.append(('Question set', question_set))
        for field in ('Answer 3', 'Answer 4'):
            column = len(FIXED) + 1 + list(FIELDS).index(field)
            sheet.column_dimensions[get_column_letter(column)].hidden = True
    packet.sheet_state = 'hidden'
    for ws in book:
        ws.freeze_panes = 'B2'
        ws.auto_filter.ref = ws.dimensions
        ws.sheet_view.showGridLines = False
        for cell in ws[1]:
            cell.font = Font(bold=True, color='FFFFFF'); cell.fill = PatternFill('solid', fgColor='244B43')
            cell.alignment = Alignment(wrap_text=True, vertical='top')
        for col in range(1, ws.max_column + 1):
            header = ws.cell(1, col).value
            width = 23
            if header in ('Item', 'Instructions', 'Question', 'Comments', 'Recommended next action') or str(header).startswith('Answer '): width = 58
            if header in ('Item ID', 'Identity token'): width = 24
            ws.column_dimensions[get_column_letter(col)].width = width
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(wrap_text=True, vertical='top')
                if isinstance(cell.value, str): cell.data_type = 's'
    for row in sheet.iter_rows(min_row=2):
        for cell in row[len(FIXED):]:
            cell.fill = PatternFill('solid', fgColor='FFF2CC'); cell.protection = Protection(locked=False)
    sheet.protection.sheet = False; sheet.protection.autoFilter = False; sheet.protection.sort = False
    # Sorting protected Excel ranges may be restricted; reviewer can unprotect without a password.
    for key, options in FIELDS.items():
        if options:
            dv = DataValidation(type='list', formula1='"' + ','.join(options) + '"', allow_blank=True)
            dv.errorTitle = 'Choose a listed response'; dv.error = 'Use a listed value or leave blank.'; dv.showErrorMessage = True
            sheet.add_data_validation(dv)
            col = get_column_letter(len(FIXED) + list(FIELDS).index(key) + 1)
            dv.add(f'{col}2:{col}{sheet.max_row}')
    for header in ('Latitude', 'Longitude'):
        column = SITE_FIELDS.index(header) + 1
        for row in range(2, sites.max_row + 1): sites.cell(row, column).number_format = '0.000000'
    for row in range(2,sheet.max_row+1): sheet.row_dimensions[row].height = 62
    style_workbook(book).save(path)


def _value(value):
    if isinstance(value, (date, datetime)): return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return value


def parse_response(path):
    path = Path(path)
    if path.stat().st_size > 15_000_000: raise ValueError('Workbook exceeds 15 MB')
    with zipfile.ZipFile(path) as archive:
        if sum(x.file_size for x in archive.infolist()) > 120_000_000: raise ValueError('Workbook expands beyond 120 MB')
        if len(archive.infolist()) > 1000: raise ValueError('Unexpected workbook structure')
    book = load_workbook(path, data_only=False, keep_links=False)
    if not {'Responses', 'Sites', 'Evidence', 'Packet'} <= set(book.sheetnames): raise ValueError('Use the issued response workbook')
    for ws in book:
        if ws.max_row > 20000 or ws.max_column > 100: raise ValueError('Workbook sheet exceeds limits')
        for row in ws:
            for cell in row:
                if cell.data_type == 'f': raise ValueError('Formulas are not accepted in returned workbooks')
    metadata = dict(book['Packet'].iter_rows(min_row=2, values_only=True))
    packet_id = metadata.get('Packet ID')
    if not isinstance(packet_id, str) or not re.fullmatch(r'site_review_[0-9]{8}T[0-9]{6}', packet_id):
        raise ValueError('Invalid packet identity')
    manifest = json.loads((PACKETS / packet_id / 'manifest.json').read_text())
    if metadata.get('Source digest') != manifest['source_digest']: raise ValueError('Packet source identity changed')
    known = {c['review_id']: c for c in manifest['items']}
    headers = [c.value for c in book['Responses'][1]]
    if headers != FIXED + list(FIELDS): raise ValueError('Response columns were changed')
    if [c.value for c in book['Sites'][1]] != SITE_FIELDS: raise ValueError('Sites columns were changed')
    issued = {}
    for cells in book['Sites'].iter_rows(min_row=2,values_only=True):
        row=dict(zip(SITE_FIELDS,cells));rid=row['Review ID']
        if rid not in known or rid in issued: raise ValueError('Invalid or duplicate Sites identity')
        issued[rid]=row
    question_set = metadata.get('Question set')
    alternate = None
    if question_set is not None:
        alternate = manifest.get('question_sets', {}).get(str(question_set))
        if alternate is None or set(issued) != set(alternate) or 'Questions' not in book:
            raise ValueError('Unknown question set for this review workbook')
        expected_questions = {(rid, i, prompt) for rid, prompts in alternate.items()
                              for i, prompt in enumerate(prompts, 1)}
        actual_questions = list(book['Questions'].iter_rows(min_row=2, values_only=True))
        if len(actual_questions) != len(expected_questions) or set(actual_questions) != expected_questions:
            raise ValueError('Issued questions were changed')
    evidence = {}; evidence_headers = [c.value for c in book['Evidence'][1]]
    if evidence_headers != ['Review ID', 'Reference', 'Description', 'Date', 'Source or author']: raise ValueError('Evidence columns were changed')
    for row in book['Evidence'].iter_rows(min_row=2, values_only=True):
        rid, ref, description, observed, author = row
        if not any((ref, description, observed, author)): continue
        if rid not in known: raise ValueError('Unknown Review ID in Evidence')
        if not ref or not description: raise ValueError('Evidence rows require a reference and description')
        evidence.setdefault(rid, []).append({'reference': str(ref), 'text': str(description), 'date': _value(observed), 'author': author})
    results = []; seen = set()
    for cells in book['Responses'].iter_rows(min_row=2, values_only=True):
        row = dict(zip(headers, map(_value, cells)))
        if row.get('Submit response') != 'Ready': continue
        rid = row['Review ID']
        if rid not in known or rid in seen: raise ValueError('Unknown or duplicate submitted Review ID')
        seen.add(rid); c = known[rid]
        identity=issued.get(rid,{})
        if identity.get('Item ID') != c['id'] or identity.get('Identity token') != item_token(c): raise ValueError('Item identity was changed')
        xy = c['geometry']['coordinates'] if c.get('geometry') else [None, None]
        if any((given is None) != (expected is None) or (expected is not None and (type(given) not in (int,float) or not math.isclose(given,expected,rel_tol=0,abs_tol=1e-10))) for given,expected in [(identity.get('Longitude'),xy[0]),(identity.get('Latitude'),xy[1])]): raise ValueError('Issued coordinates were changed')
        values = {key: row.get(key) for key in FIELDS}
        for key, options in FIELDS.items():
            if values[key] is not None and options and values[key] not in options: raise ValueError('Invalid choice in ' + key)
            if isinstance(values[key], str) and len(values[key]) > 4000: raise ValueError('Response text exceeds 4000 characters')
        for key in ('Reviewer', 'Review date', 'Evidence basis', 'Confidence'):
            if not values[key]: raise ValueError('Ready responses require ' + key)
        for key in ('Review date', 'Observation date'):
            if values[key]:
                try: date.fromisoformat(str(values[key]))
                except ValueError: raise ValueError('Dates must use YYYY-MM-DD')
        if not any(values[key] for key in ('Answer 1', 'Answer 2', 'Answer 3', 'Answer 4', 'Comments')):
            raise ValueError('Ready responses require an answer or explanatory comment')
        for key in MEASUREMENTS:
            value = values[key]
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 10000
                                      or key in MEASUREMENTS[:2] and value < 0): raise ValueError('Invalid measurement in ' + key)
        if any(values[key] is not None for key in MEASUREMENTS[2:]) and not values['Elevation datum']:
            raise ValueError('Elevation measurements require a named datum')
        if any(values[key] is not None for key in MEASUREMENTS) and not values['Measurement method']:
            raise ValueError('Measurements require a measurement method or survey reference')
        prompts = alternate[rid] if alternate is not None else questions(c)
        if any(values[f'Answer {i}'] is not None for i in range(len(prompts) + 1, 5)):
            raise ValueError('Answers must match the questions issued for this item')
        response = {'packet_id': packet_id, 'review_id': rid, 'questions': prompts,
                    'answers': values, 'evidence': evidence.get(rid, [])}
        response['response_sha256'] = review.digest(response)
        results.append((c, response))
    return manifest, results


def import_workbook(path, apply=False, expected_revision=None):
    manifest, responses = parse_response(path)
    context = review.case_context(manifest['context']['case'], manifest['context']['snapshot'])
    if context != manifest['context']: raise review.Conflict('Case/terrain changed since this packet; reconcile before import')
    if review.file_identity(review.SEEDS, True)['sha256'] != manifest['seed_sha256']:
        raise review.Conflict('Review catalog changed since this packet')
    from .water_network_view import scope
    _, folder = scope(context['case'])
    if review.file_identity(folder / 'ports.geojson', True)['sha256'] != manifest['port_sha256']:
        raise review.Conflict('Mapped contact source changed since this packet')
    with review.store_lock():
        ledger = review._read(); updates = []; skipped = []
        for candidate, response in responses:
            previous = ledger['records'].get(candidate['id'])
            if previous and any(previous[k] != candidate[k] for k in ('geometry', 'source_refs', 'candidate_type')):
                raise review.Conflict('Stored candidate identity differs from packet')
            if previous and any(x['response_sha256'] == response['response_sha256'] for x in previous.get('expert_responses', [])):
                skipped.append(candidate['review_id']); continue
            updates.append((candidate, response))
        result = {'packet_id': manifest['packet_id'], 'revision': ledger['revision'], 'ready_rows': len(responses),
                  'new_responses': len(updates), 'already_imported': skipped, 'applied': False,
                  'review_ids': [c['review_id'] for c, _ in updates], 'limits': 'Annotations only; no model inputs or runs change.'}
        if not apply: return result
        if type(expected_revision) is not int or expected_revision != ledger['revision']:
            raise review.Conflict('Ledger revision changed; preview again before applying')
        if review.case_context(context['case'], context['snapshot']) != context:
            raise review.Conflict('Case changed during import; preview again')
        for candidate, response in updates:
            before = copy.deepcopy(ledger['records'].get(candidate['id']))
            record = copy.deepcopy(before) if before else {k: copy.deepcopy(candidate[k]) for k in
                ('id', 'title', 'candidate_type', 'origin', 'geometry', 'source_refs')}
            answer = response['answers']
            if before is None:
                record.update(status='unresolved', interpretation='', uncertainty='External expert response requires model-team assessment.',
                              next_action=answer['Recommended next action'] or 'Assess returned site evidence before changing any scenario.',
                              reviewer=answer['Reviewer'], evidence=[], context=copy.deepcopy(context))
            record.setdefault('expert_responses', []).append(response)
            record['evidence'].extend({'text': e['text'], 'reference': e['reference']} for e in response['evidence'])
            record['updated_utc'] = review.utc(); ledger['revision'] += 1
            ledger['records'][record['id']] = record
            ledger['history'].append({'revision': ledger['revision'], 'timestamp_utc': record['updated_utc'],
                'id': record['id'], 'action': 'import_site_expert_response', 'before': before, 'after': copy.deepcopy(record)})
        if updates: review._atomic_write(ledger)
        result.update(applied=True, revision=ledger['revision'])
        return result
