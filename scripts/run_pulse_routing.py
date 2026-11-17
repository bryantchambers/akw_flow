#!/usr/bin/env python3
"""Prepare, submit and analyse a private native-resolution pulse-routing test."""
import argparse,csv,hashlib,json,os,subprocess,sys
from datetime import datetime,timezone
from pathlib import Path
import numpy as np
import rasterio,shapefile
from rasterio.features import rasterize
from rasterio.windows import from_bounds
from shapely.geometry import shape,box,mapping
from shapely import make_valid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from hydraulics.pulse_routing import RoutingPlan,simulate
ROOT=Path(__file__).resolve().parents[1];BASE=ROOT/'assets/private/water_system'


def write(path,data):
    temp=path.with_suffix('.tmp.json');temp.write_text(json.dumps(data,indent=2,allow_nan=False));temp.replace(path)


def prepare():
    cfg=json.loads((ROOT/'configs/pulse_routing.json').read_text());pilot=json.loads((ROOT/cfg['pilot_domain_config']).read_text())
    cx,cy=pilot['center_utm_m'];half=pilot['extent_m']/2;crop=box(cx-half,cy-half,cx+half,cy+half)
    source=BASE/'hydraulics_gpu/terrain.tif'
    with rasterio.open(source) as src:
        window=from_bounds(*crop.bounds,src.transform).round_offsets().round_lengths();z=src.read(1,window=window);tf=src.window_transform(window)
        if src.res!=(.5,.5) or src.crs.to_epsg()!=32648 or np.any(z==src.nodata):raise ValueError('Native valid 0.5 m terrain required')
        # The source grid has a fractional UTM origin. Clip vectors to actual
        # native window bounds, not the nominal box (which can erase edge cells).
        crop=box(*src.window_bounds(window))
    water=[];canals=[];bodies=[];moat=None
    for rec in shapefile.Reader(str(ROOT/'assets/private/humanum_danish_edna/angkor_center_features')).iterShapeRecords():
        typ=int(rec.record['TYPE'])
        if typ not in (1,2,4):continue
        raw=rec.shape
        if not box(*raw.bbox).intersects(crop):continue
        geom=make_valid(shape(raw.__geo_interface__))
        if not geom.intersects(crop):continue
        clipped=geom.intersection(crop);water.append((mapping(clipped),1))
        if typ==2:canals.append((mapping(clipped),1))
        if typ in (1,4):bodies.append((mapping(clipped),1))
        if str(rec.record['FID'])==cfg['moat_source_id'].split(':')[0]:moat=geom
    # Where present, linear water traces use the existing 2 m wet-footprint
    # convention. The inlet at this site is supported by a canal polygon.
    for rec in shapefile.Reader(str(ROOT/'assets/private/humanum_danish_edna/angkor_center_lineartraces')).iterShapeRecords():
        if int(rec.record['TYPE'])!=2 or not box(*rec.shape.bbox).buffer(1).intersects(crop):continue
        geom=make_valid(shape(rec.shape.__geo_interface__).buffer(1)).intersection(crop)
        if not geom.is_empty:water.append((mapping(geom),1));canals.append((mapping(geom),1))
    if moat is None:raise ValueError('Expected moat missing')
    def mask(geometries):return rasterize(geometries,out_shape=z.shape,transform=tf,dtype='uint8').astype(bool)
    wet=mask(water);conduit=mask(canals);storage=mask(bodies);moat_mask=mask([(mapping(moat.intersection(crop)),1)])
    from scipy.ndimage import label
    segments,n=label(conduit[0]);options=[np.flatnonzero(segments==i) for i in range(1,n+1)]
    north=min(options,key=lambda x:abs(x.mean()-z.shape[1]/2))
    northstage=float(np.percentile(z[0,north],25)+cfg['boundary_depth_above_local_p25_m'])
    southstage=float(np.percentile(z[moat_mask],25)+cfg['boundary_depth_above_local_p25_m'])
    # Initial canal stages decrease toward the moat; nothing is excavated or burned in.
    rr,cc=np.indices(z.shape);y=tf.f+(rr+.5)*tf.e
    moat_north=max(np.nonzero(moat_mask)[0].min(),1)
    stage=southstage+(northstage-southstage)*np.clip(1-rr/moat_north,0,1)
    h=np.where(wet,np.maximum(stage-z,0),0.)
    labels=np.where(moat_mask,1,np.where(storage,2,0)).astype('int16')
    source_rows=(rr>=70)&(rr<90);source_mask=source_rows&conduit&(h>.05)&(labels==0)
    si=np.flatnonzero(source_mask)
    if not len(si):raise ValueError('No wet interior channel source found')
    east=np.flatnonzero(moat_mask[:,-1])*z.shape[1]+z.shape[1]-1
    south=(z.shape[0]-1)*z.shape[1]+np.flatnonzero(moat_mask[-1]);east=east[east//z.shape[1]!=z.shape[0]-1]
    if not len(east) or not len(south):raise ValueError('Both crop-moat outlets required')
    boundary={'north':north.tolist(),'east':east.tolist(),'south':south.tolist()}
    run=BASE/'pulse_tests'/datetime.now(timezone.utc).strftime('pulse_%Y%m%dT%H%M%S');run.mkdir(parents=True)
    np.savez_compressed(run/'domain.npz',terrain=z,initial_depth=h,labels=labels,source_indices=si,north=north,east=east,south=south,conduit=conduit)
    meta={'status':'prepared','id':run.name,'configuration':cfg,'shape':list(z.shape),'transform':list(tf)[:6],
          'bounds_utm_m':list(crop.bounds),'solver_spacing_m':.5,'area_km2':z.size*.25/1e6,'source':str(source.relative_to(ROOT)),
          'source_state':{'size':source.stat().st_size,'mtime_ns':source.stat().st_mtime_ns},
          'crop_sha256':hashlib.sha256(z.tobytes()).hexdigest(),'north_stage_m':northstage,'outlet_stage_m':southstage,
          'moat_polygon_fraction_in_crop':moat.intersection(crop).area/moat.area,'moat_source_id':cfg['moat_source_id'],
          'source_cells':len(si),'boundary_cells':{k:len(v) for k,v in boundary.items()},
          'limits':['Artificial crop boundaries, not reviewed historical inflows/outlets.','Moat storage is a cropped segment, not the complete moat.','Initial levels and forcing are hypothetical.','Mapped linear water traces use an assumed 2 m initial wet footprint; terrain is unmodified.','Boundary cells clamp stage; incoming external water is tracer-free.','No calibrated physical dispersion, groundwater, sediment or contaminant kinetics.','High-Froude locations require independent hydraulic review.']}
    write(run/'manifest.json',meta);write(BASE/'pulse_test.json',{'id':run.name});return run


def make_plan(data,meta,cfg,kind):
    z=data['terrain'];labels=data['labels'];rows,cols=z.shape;duration=cfg['duration_s'];north=meta['north_stage_m'];out=meta['outlet_stage_m']
    offsets=cfg['upstream_stage_offset_m'] if kind=='stage_pulse' else [[0,0],[duration,0]]
    boundaries=[{'id':'north_stage','indices':data['north'],'stage_m':[[t,north+v] for t,v in offsets]},
                {'id':'east_moat_crop','indices':data['east'],'stage_m':[[0,out],[duration,out]]},
                {'id':'south_moat_crop','indices':data['south'],'stage_m':[[0,out],[duration,out]]}]
    zones=[{'id':name,'indices':np.flatnonzero(labels==i)} for i,name in enumerate(['channel_and_land','cropped_moat_segment','other_mapped_storage'])]
    gauges=[]
    for fraction in [.2,.4]:
        row=int(rows*fraction);columns=np.flatnonzero(data['conduit'][row])
        if len(columns):gauges.append({'id':f'canal_row_{row}','orientation':1,'indices':row*cols+columns,'sign':1})
    for k,name in [(1,'moat_internal_boundary'),(2,'side_storage_internal_boundary')]:
        mask=labels==k
        r,c=np.nonzero(mask[:,:-1]!=mask[:,1:]);ix=r*cols+c;ox=np.zeros(len(ix),int);sx=np.where(mask[r,c],1,-1)
        r,c=np.nonzero(mask[:-1]!=mask[1:]);iy=r*cols+c;oy=np.ones(len(iy),int);sy=np.where(mask[r,c],1,-1)
        gauges.append({'id':name,'indices':np.r_[ix,iy],'orientation':np.r_[ox,oy],'sign':np.r_[sx,sy]})
    source={'indices':data['source_indices'],'start_s':cfg['pulse_start_s'],'end_s':cfg['pulse_end_s'],'mass_kg':cfg['pulse_mass_kg']}
    cfg['monitor_indices']=[int(source['indices'][len(source['indices'])//2])]+[int(g['indices'][len(g['indices'])//2]) for g in gauges[:2]]
    return RoutingPlan(z,cfg,boundaries,source,zones,gauges)


def run_case(run,meta,data,kind,dtfactor=1):
    case=run/kind
    if (case/'summary.json').exists():return json.loads((case/'summary.json').read_text())
    if case.exists():raise ValueError('Partial case exists; archive it explicitly before rerunning')
    case.mkdir();cfg=dict(meta['configuration']);cfg['dt_max_s']*=dtfactor
    if kind=='timestep_check':
        kind_forcing='stage_pulse';cfg['cfl']*=.5
    else:kind_forcing=kind
    plan=make_plan(data,meta,cfg,kind_forcing);z=data['terrain'];h=data['initial_depth'];files=[]
    def snapshot(t,depth,mass):
        name=f'snapshot_{int(round(t)):05d}.npz';np.savez_compressed(case/name,depth=depth.astype('float32'),mass_per_area=mass.astype('float32'));files.append({'time_s':t,'file':name})
    def progress(p):write(case/'progress.json',{'status':'running',**p});print(kind,p,flush=True)
    write(case/'configuration.json',cfg)
    result=simulate(z,h,cfg,plan,'gpu',snapshot,progress)
    times=np.array([r['time_s'] for r in result['records']])
    expected=np.arange(0,cfg['duration_s']+1e-8,cfg['routing_interval_s'])
    if expected[-1]<cfg['duration_s']-1e-8:expected=np.r_[expected,cfg['duration_s']]
    if len(times)!=len(expected) or not np.allclose(times,expected,rtol=0,atol=1e-8):
        raise ValueError('Routing observations are missing or duplicated')
    np.savez_compressed(case/'final.npz',depth=result['depth'],mass_per_area=result['mass_per_area'],qx=result['qx'],qy=result['qy'],momentum_depth=result['momentum_depth'])
    write(case/'routing.json',{'records':result['records'],'boundaries':[b['id'] for b in plan.boundaries],'gauges':[g['id'] for g in plan.gauges],'zones':[s['id'] for s in plan.zones],'snapshots':files})
    water=result['water_budget'];tracer=result['tracer_budget']
    if abs(water['residual_m3'])>1e-8*max(water['initial_m3']+water['boundary_in_m3'],1) or abs(tracer['residual_kg'])>1e-8*max(1,tracer['injected_kg']):raise ValueError('Routing budget failed')
    if not np.isclose(tracer['injected_kg'],cfg['pulse_mass_kg'],rtol=1e-10):raise ValueError('Incomplete tracer injection')
    records=result['records'];times=np.array([r['time_s'] for r in records]);exports=np.array([np.array(r['boundary_cumulative'])[:,3].sum() for r in records])
    fractions=exports/tracer['injected_kg'];release={}
    for f in [.1,.5,.9]:
        found=np.flatnonzero(fractions>=f);release[str(f)]=None if not len(found) else {'bracket_since_pulse_start_s':[float(times[max(0,found[0]-1)]-cfg['pulse_start_s']),float(times[found[0]]-cfg['pulse_start_s'])]}
    predictor=z+result['momentum_depth'];fr=[]
    for ori,q in [(0,result['qx'][:,:-1]),(1,result['qy'][:-1])]:
        d=np.maximum(predictor[:,:-1],predictor[:,1:])-np.maximum(z[:,:-1],z[:,1:]) if ori==0 else np.maximum(predictor[:-1],predictor[1:])-np.maximum(z[:-1],z[1:])
        fr.append(int(np.count_nonzero((d>=.01)&(abs(q)>np.sqrt(9.80665*np.maximum(d,0)**3)))))
    summary={'status':'complete','case':kind,'configuration':cfg,'execution':result['execution'],'steps':result['steps'],
             'water_budget':water,'tracer_budget':tracer,'remaining_fraction':tracer['final_kg']/tracer['injected_kg'],
             'exit_fraction':tracer['boundary_out_kg']/tracer['injected_kg'],'release_fraction_brackets':release,
             'final_high_froude_faces_depth_ge_1cm':sum(fr),'interpretation':'First exit from this controlled crop through clean-water stage boundaries; missing release fractions are censored, not extrapolated.',
             'limits':meta['limits']}
    write(case/'summary.json',summary);write(case/'progress.json',{'status':'complete','time_s':cfg['duration_s']});return summary


def execute(run):
    if not os.environ.get('SLURM_JOB_ID'):raise RuntimeError('Submit through Slurm; GPU environment belongs on the A100')
    meta=json.loads((run/'manifest.json').read_text());meta['status']='running';meta['slurm_job_id']=os.environ['SLURM_JOB_ID'];write(run/'manifest.json',meta)
    snapshots=run/'code_snapshots';snapshots.mkdir(exist_ok=True)
    sources=[ROOT/'hydraulics'/name for name in ['native_grid.py','native_gpu.py','pulse_routing.py','pulse_routing_gpu.py']]+[Path(__file__)]
    meta['executed_code_sha256']={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sources}
    for p in sources:(snapshots/p.name).write_bytes(p.read_bytes())
    write(run/'manifest.json',meta)
    data=np.load(run/'domain.npz');summaries=[]
    for name,factor in [('control',1),('stage_pulse',1),('timestep_check',.5)]:
        summaries.append(run_case(run,meta,data,name,factor))
        # Keep each independent experiment within one allocated GPU without stale arrays.
        import gc;gc.collect()
        from numba import cuda
        cuda.current_context().deallocations.clear()
    a=np.load(run/'stage_pulse/final.npz');b=np.load(run/'timestep_check/final.npz')
    comparison={'maximum_depth_difference_m':float(np.max(abs(a['depth']-b['depth']))),
                'rms_depth_difference_m':float(np.sqrt(np.mean((a['depth']-b['depth'])**2))),
                'exit_fraction_difference':abs(summaries[1]['exit_fraction']-summaries[2]['exit_fraction'])}
    passed=all(comparison[k]<=meta['configuration']['acceptance'][k] for k in comparison)
    meta.update(status='complete' if passed else 'needs_review',summaries=summaries,timestep_comparison=comparison,
                timestep_check_passed=passed,validation='Exploratory numerical routing check, not field or historical validation',completed_utc=datetime.now(timezone.utc).isoformat());write(run/'manifest.json',meta)
    print(json.dumps({'status':'complete','run':str(run),'comparison':comparison}),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--prepare',action='store_true');p.add_argument('--submit',action='store_true');p.add_argument('--run',type=Path);args=p.parse_args()
    if args.run:
        try:execute(args.run.resolve())
        except Exception as e:
            path=args.run/'manifest.json';m=json.loads(path.read_text());m.update(status='failed',error=str(e));write(path,m);raise
    elif args.prepare or args.submit:
        run=prepare();print(run,flush=True)
        if args.submit:
            r=subprocess.run(['sbatch','--parsable','--chdir',str(ROOT),str(ROOT/'scripts/slurm/pulse_routing.sbatch'),str(run)],check=True,text=True,capture_output=True)
            m=json.loads((run/'manifest.json').read_text());m.update(status='queued',slurm_job_id=r.stdout.strip().split(';')[0]);write(run/'manifest.json',m);print(r.stdout.strip())
    else:p.error('Use --prepare, --submit or --run')


if __name__=='__main__':main()
