"""Published monsoon results and working-suite progress for the dashboard."""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / 'knowledge/Monsoon rainfall/results'
WORK = ROOT / 'assets/private/water_system/monsoon_suites'
HISTORY = WORK.with_name('monsoon_historical_forcing')
RUN_ID = re.compile(r'monsoon_[0-9]{8}T[0-9]{6}Z_(controlled|historical)')
FIGURES = {'storm_response.png', 'ponding_and_losses.png', 'storm_animation.gif'}
FORCING_FILES = {
    'rainfall_events.csv', 'rolling_event_counts.csv', 'seasonal_water_balance_timeseries.csv',
    'candidate_upstream_basin.tif',
}


def read(path):
    with path.open() as stream:
        return json.load(stream)


def checked_file(folder, name):
    if not name or Path(name).name != name or name in ('.', '..'):
        raise FileNotFoundError(name)
    path = (folder / name).resolve()
    if path.parent != folder.resolve() or not path.is_file():
        raise FileNotFoundError(name)
    return path


def verified_run(suite):
    if not RUN_ID.fullmatch(suite):
        raise FileNotFoundError(suite)
    folder = PUBLIC / suite
    try:
        verification = read(checked_file(folder, 'verification.json'))
        summary = read(checked_file(folder, 'summary.json'))
        if (verification['status'] != 'passed' or summary['status'] != 'complete'
                or summary['id'] != suite or verification['cases'] != len(summary['cases'])):
            raise FileNotFoundError(suite)
    except (ValueError, KeyError) as exc:
        raise FileNotFoundError(suite) from exc
    return folder, summary, verification


def forcing_files():
    try:
        verification = read(checked_file(HISTORY, 'verification.json'))
        if verification['status'] == 'passed':
            return FORCING_FILES & verification['sha256'].keys()
    except (OSError, ValueError, KeyError):
        pass
    return set()


def result_file(suite, name):
    if suite == 'forcing':
        if name in forcing_files():
            return checked_file(HISTORY, name)
        raise FileNotFoundError(name)
    folder, summary, verification = verified_run(suite)
    if name not in summary['available_files'] or name not in verification['sha256']:
        raise FileNotFoundError(name)
    return checked_file(folder, name)


def status():
    published = []
    for folder in sorted(PUBLIC.glob('monsoon_*'), reverse=True):
        try:
            _, summary, verification = verified_run(folder.name)
        except FileNotFoundError:
            continue
        published.append({
            'id': folder.name, 'kind': summary['kind'], 'cases': len(summary['cases']),
            'files': sorted(set(summary['available_files']) & set(verification['sha256'])),
        })
    working = []
    for folder in sorted(WORK.glob('monsoon_*'), reverse=True):
        if not RUN_ID.fullmatch(folder.name) or any(row['id'] == folder.name for row in published):
            continue
        try:
            run = read(folder / 'manifest.json')
            job = read(folder / 'submission.json') if (folder / 'submission.json').is_file() else {}
            cases = []
            for name in run['case_order']:
                progress = folder / name / 'progress.json'
                row = read(progress) if progress.is_file() else {'status': 'queued' if job else 'prepared'}
                cases.append({'id': name, **row})
        except (OSError, ValueError, KeyError):
            continue
        working.append({'id': folder.name, 'kind': run['kind'], 'job': job.get('job_id'),
                        'depends_on': job.get('depends_on'), 'cases': cases})
    forcing = [name for name in sorted(forcing_files()) if (HISTORY / name).is_file()]
    return {'published': published, 'working': working, 'forcing': forcing}
