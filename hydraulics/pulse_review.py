"""Allowlisted pulse-test reports; raw survey and simulation arrays stay private."""
import json,re,mimetypes
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'assets/private/water_system'
REPORT=ROOT/'knowledge/Fixed-terrain model/Pulse routing test'
PLAN=ROOT/'knowledge/Fixed-terrain model/Flow network and hydrograph development plan.pdf'
FILES={'Pulse_routing_test_results.pdf','hydrographs.png','tracer_recovery.png','domain_and_controls.png','pulse_response.png',
       'input_and_breakthrough.png','connected_benchmark.png','connected_benchmark.csv','connected_benchmark.json',
       'control_final_tracer.png','stage_pulse_final_tracer.png','control_hydrographs.csv','stage_pulse_hydrographs.csv','timestep_check_hydrographs.csv'}


def status():
    pointer=BASE/'pulse_test.json'
    if not pointer.exists():return {'ready':False,'status':'not prepared'}
    name=json.loads(pointer.read_text())['id']
    if not re.fullmatch(r'pulse_[0-9]{8}T[0-9]{6}',name):raise ValueError('Invalid pulse run')
    manifest=json.loads((BASE/'pulse_tests'/name/'manifest.json').read_text())
    review=REPORT/'review.json'
    if review.exists():
        data=json.loads(review.read_text())
        if data['run_id']==name and (REPORT/'Pulse_routing_test_results.pdf').exists():
            return {**data,'ready':True}
    return {'ready':False,'status':manifest['status'],'run_id':name,'slurm_job_id':manifest.get('slurm_job_id'),'error':manifest.get('error')}


def derivative(name):
    if name=='plan.pdf' and PLAN.is_file():return PLAN,'application/pdf'
    info=status()
    if not info['ready']:raise FileNotFoundError('Pulse review not ready')
    allowed=FILES|{f['file'] for f in info['frames']}
    if name not in allowed:raise FileNotFoundError('Unknown pulse derivative')
    file=REPORT/name
    if file.parent!=REPORT or not file.is_file():raise FileNotFoundError('Missing pulse derivative')
    return file,mimetypes.guess_type(file.name)[0] or 'application/octet-stream'
