#!/usr/bin/env python3
"""Prepare a monsoon suite and execute one restartable A100 case."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from hydraulics.monsoon_forcing import Forcing, controlled_forcing, legacy_forcing

BASE = ROOT/'assets/private/water_system/monsoon_suites'
CONFIG = ROOT/'configs/monsoon_scenarios.json'


def read(path):
    return json.loads(path.read_text())


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def write(path, value):
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(value,indent=2,allow_nan=False)+'\n')
    pending.replace(path)


def prepare(kind, historical=None):
    spec = read(CONFIG)
    basis = ROOT/spec['preliminary_basis']
    old = read(basis/'manifest.json')
    config = {**old['configuration'], **{key: spec[key] for key in ('soil_capacity_mm','soil_drainage_hours','checkpoint_hours')}}
    if kind=='controlled':
        cases = {s['id']:{**s,'event_end_s':s['rain_hours']*3600} for s in spec['controlled']}
        forcing = {key:controlled_forcing(s['rain_hours']) for key,s in cases.items()}
    elif kind=='historical':
        pack = read(historical/'historical_cases.json')
        cases = {s['id']:s for s in pack['cases']}
        forcing = {key:Forcing.read(historical/s['forcing_file']) for key,s in cases.items()}
    else:
        config['soil_capacity_mm'] = 1.e6
        s = old['configuration']['scenarios'][1]
        cases = {'legacy_medium':{**s,'id':'legacy_medium','soil_active':False,'initial_soil_fraction':0.,
                                  'inlet_tag_start_s':1200,'inlet_tag_end_s':1800,'event_end_s':3600,
                                  'tag_moat':False}}
        forcing = {'legacy_medium':legacy_forcing(config,s)}
    ident = 'monsoon_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+kind
    output = BASE/ident
    output.mkdir(parents=True)
    (output/'forcing').mkdir()
    (output/'code').mkdir()
    shutil.copyfile(basis/'domain.npz',output/'domain.npz')
    files = [Path(__file__), ROOT/'hydraulics/monsoon_gpu.py', ROOT/'hydraulics/monsoon_forcing.py',
             ROOT/'hydraulics/native_gpu.py', CONFIG]
    for f in files:
        shutil.copyfile(f,output/'code'/f.name)
    for name,value in forcing.items():
        path = output/'forcing'/f'{name}.csv'
        value.write(path)
        cases[name].update(forcing_sha256=digest(path),rainfall_mm=value.rain_total_mm,duration_h=value.duration/3600)
    manifest = {'id':ident,'kind':kind,'state':'prepared','basis':str(basis.relative_to(ROOT)),
                'configuration':config,'domain':old['domain'],'domain_sha256':digest(output/'domain.npz'),
                'references_xy':old['references_xy'],'initial_moat_stage_m_provisional':old['initial_moat_stage_m_provisional'],
                'cases':cases,'case_order':list(cases),'code_sha256':{f.name:digest(f) for f in files}}
    if historical:
        manifest['historical_package'] = str(historical.resolve())
        manifest['historical_package_sha256'] = digest(historical/'historical_cases.json')
    write(output/'manifest.json',manifest)
    print(output,flush=True)
    return output


def execute(run, case_id):
    import numpy as np
    from hydraulics.monsoon_gpu import simulate, FIELDS
    manifest = read(run/'manifest.json')
    config = manifest['configuration']
    if case_id.isdigit():
        case_id = manifest['case_order'][int(case_id)]
    scenario = manifest['cases'][case_id]
    case = run/case_id
    case.mkdir(exist_ok=True)
    if (case/'summary.json').is_file():
        print(f'{case_id} already complete',flush=True)
        return
    path = run/'forcing'/f'{case_id}.csv'
    if (digest(path)!=scenario['forcing_sha256'] or
        digest(run/'domain.npz')!=manifest['domain_sha256']):
        raise ValueError('Prepared input changed')
    if digest(ROOT/'hydraulics/monsoon_gpu.py') != manifest['code_sha256']['monsoon_gpu.py']:
        raise ValueError('Solver code changed after preparation')
    forcing = Forcing.read(path)
    with np.load(run/'domain.npz') as data:
        domain = {k:data[k] for k in ('terrain','initial_depth','moat','mapped_water','inlet','crest','outlet_width')}
    valid = np.isfinite(domain['terrain'])
    area = config['spacing_m']**2
    event_end = scenario['event_end_s']
    if 'initial_moat_stage_m' in scenario:
        moat = domain['moat']
        domain['initial_depth'][moat] = np.maximum(0.,scenario['initial_moat_stage_m']-domain['terrain'][moat])
    h0 = domain['initial_depth'].copy()
    initially_dry = h0 < config['wet_depth_m']
    baseline_wet = domain['moat']
    np.savez_compressed(case/'initial.npz',depth=h0)
    history_file = case/'history.json'
    checkpoint_file = case/'checkpoint.npz'
    history = read(history_file) if history_file.is_file() else []
    resume = None
    if checkpoint_file.is_file():
        with np.load(checkpoint_file) as check:
            metadata = json.loads(str(check['metadata']))
            if metadata['forcing_sha256']!=scenario['forcing_sha256']:
                raise ValueError('Checkpoint belongs to another forcing')
            resume = ({key:check[key] for key in check.files if key!='metadata'}, metadata['state'])
        history = [row for row in history if row['time_s']<=resume[1]['time_s']]
    else:
        history = []

    def store_npz(path, **arrays):
        temporary = path.with_suffix('.tmp.npz')
        np.savez_compressed(temporary,**arrays)
        temporary.replace(path)

    def save_checkpoint(meta, fields):
        store_npz(checkpoint_file,**fields,metadata=np.array(json.dumps(
            {'state':meta,'forcing_sha256':scenario['forcing_sha256'],'domain_sha256':manifest['domain_sha256']})))

    def snapshot(meta, fields, metrics):
        t = meta['time_s']
        h = fields['h']
        a,m = fields['tag_a'],fields['tag_m']
        name = f'{int(t):07d}.npz'
        store_npz(case/name, depth=h[::2,::2].astype('float32'), inlet_tag=a[::2,::2].astype('float32'),
                  moat_tag=m[::2,::2].astype('float32'))
        totals={k:float(metrics[FIELDS.index(k)].sum()*area) for k in
                ('evaporation','infiltration','seepage','southwest_outfall','southeast_outfall')}
        totals.update({k:float(metrics[FIELDS.index(k)].sum()) for k in ('crest_south_m3','crest_north_m3')})
        current=forcing.at(min(t,forcing.duration-1e-6))
        crest=domain['crest']
        history.append(dict(meta,**totals,file=name,rain_mm_h=current.rain_mm_h,
                            inlet_rate_m3_s=current.inflow(min(t,forcing.duration-1e-6)),
                            tailwater_sw_m=current.tailwater_sw_m,tailwater_se_m=current.tailwater_se_m,
                            moat_storage_m3=float(h[baseline_wet].sum()*area),
                            moat_stage_m=float(np.median((h+domain['terrain'])[baseline_wet & (h>.01)]))
                            if np.any(baseline_wet & (h>.01)) else None,
                            max_crest_depth_m=float(h[crest].max()) if crest.any() else 0.,
                            max_depth_m=float(h.max()),
                            wet_m2=float((h>=.01).sum()*area),
                            new_wet_m2=float((initially_dry & (h>=.01)).sum()*area),
                            inlet_tag_m3=float(a.sum()*area),
                            inlet_tag_in_moat_m3=float(a[baseline_wet].sum()*area),
                            moat_tag_m3=float(m.sum()*area)))
        write(history_file,history)
        write(case/'progress.json',{'status':'running','seconds':t,'total_seconds':forcing.duration})

    fields,budget=simulate(domain,config,scenario,forcing,snapshot,save_checkpoint,resume)
    store_npz(case/'diagnostics.npz',**{k:fields[k].astype('float32') for k in ('h','tag_a','tag_m','soil',*FIELDS)})
    final_h = fields['h']
    end_row=history[-1]
    anchor={}
    for hours in (0,24,72):
        t=event_end+3600*hours
        record=next((x for x in history if x['time_s']==t),None)
        if record:
            anchor[str(hours)]={k:record[k] for k in ('wet_m2','new_wet_m2','moat_storage_m3','moat_tag_m3')}
    tag=budget['tagged_m3']['moat_tag']
    crossed=next((x['time_s'] for x in history if x['time_s']>=event_end and
                  tag['release']>0 and x['moat_tag_m3']<=.5*tag['release']),None)
    prior=max((x['time_s'] for x in history if event_end<=x['time_s']<(crossed or event_end)),default=event_end)
    summary=dict(budget,status='complete',case=scenario,final_wet_area_m2=end_row['wet_m2'],
                 peak_depth_m=float(fields['peak_depth'][valid].max()),
                 peak_crest_depth_m=max(x['max_crest_depth_m'] for x in history),
                 crest_south_m3=end_row['crest_south_m3'],crest_north_m3=end_row['crest_north_m3'],
                 peak_moat_storage_m3=max(x['moat_storage_m3'] for x in history),recession_snapshots=anchor,
                 moat_tag_half_time_hours_after_rain=[(prior-event_end)/3600,(crossed-event_end)/3600] if crossed is not None else None,
                 moat_tag_last_observed_hours=(forcing.duration-event_end)/3600,
                 shallow_slow_persistent_area_m2=float(np.sum((final_h>=.01)&(final_h<=.3)&
                                                            (fields['recession_wet_hours']>=6)&(fields['shallow_slow_hours']>=6))*area))
    write(case/'summary.json',summary)
    write(case/'progress.json',{'status':'complete','seconds':forcing.duration,'total_seconds':forcing.duration})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    work=parser.add_subparsers(dest='command',required=True)
    p=work.add_parser('prepare')
    p.add_argument('--kind',choices=('controlled','historical','legacy'),default='controlled')
    p.add_argument('--historical',type=Path)
    p=work.add_parser('execute')
    p.add_argument('run',type=Path)
    p.add_argument('--case',required=True)
    args=parser.parse_args()
    if args.command=='prepare':
        if args.kind=='historical' and args.historical is None:
            parser.error('--historical must point to a prepared forcing package')
        prepare(args.kind,args.historical)
    else:
        execute(args.run,args.case)


if __name__=='__main__':
    main()
