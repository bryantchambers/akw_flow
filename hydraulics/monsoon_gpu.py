"""Fixed-terrain surface flow with interval forcing, soil storage and two water tags."""
import math
import time

import numpy as np
from numba import cuda

from . import native_gpu as native

FIELDS = (
    'evaporation', 'infiltration', 'seepage', 'soil_drainage', 'southwest_outfall', 'southeast_outfall',
    'inlet_tag_evaporation', 'inlet_tag_infiltration', 'inlet_tag_seepage',
    'inlet_tag_southwest_outfall', 'inlet_tag_southeast_outfall',
    'moat_tag_evaporation', 'moat_tag_infiltration', 'moat_tag_seepage',
    'moat_tag_southwest_outfall', 'moat_tag_southeast_outfall',
    'wet_hours', 'recession_wet_hours', 'shallow_slow_hours', 'peak_depth',
    'inlet_tag_exposure_h', 'moat_tag_exposure_h', 'crest_south_m3', 'crest_north_m3',
)


@cuda.jit(cache=True)
def advance_moat_tag(h, mass, qx, qy, target, cols, dt_over_dx):
    i = cuda.grid(1)
    if i >= h.size:
        return
    c = native.concentration(mass[i], h[i])
    east = qx[i]
    south = qy[i]
    f_e = east*(native.concentration(mass[i+1], h[i+1]) if east<0 and i%cols+1<cols else c)
    f_s = south*(native.concentration(mass[i+cols], h[i+cols]) if south<0 and i+cols<h.size else c)
    f_w = 0.
    f_n = 0.
    if i%cols:
        west = qx[i-1]
        f_w = west*(native.concentration(mass[i-1], h[i-1]) if west>=0 else c)
    if i>=cols:
        north = qy[i-cols]
        f_n = north*(native.concentration(mass[i-cols], h[i-cols]) if north>=0 else c)
    target[i] = max(0.,mass[i]+dt_over_dx*(f_w+f_n-f_e-f_s))


@cuda.jit(cache=True)
def close_step(z, h, tag_a, tag_m, qx, qy, soil, land, inlet, outlet, crest, accum,
               cols, dx, dt, stage_sw, stage_se, source, tag_source, recession,
               evap_step, capacity, decay, inf_step, seep_step, out_coef,
               wet_threshold, shallow_threshold, slow_threshold):
    i = cuda.grid(1)
    if i>=h.size or not math.isfinite(z[i]):
        return
    area = dx*dx
    hh = h[i]
    if inlet[i]:
        hh += source
        if tag_source:
            tag_a[i] += source
    drain = soil[i]*decay if land[i] else 0.
    soil[i] -= drain
    potential_inf = min(inf_step,max(0.,capacity-soil[i])) if land[i] else 0.
    potential_seep = 0. if land[i] else seep_step
    potential = evap_step+potential_inf+potential_seep
    scale = min(1.,hh/potential) if potential>0 else 0.
    evaporation = scale*evap_step
    infiltration = scale*potential_inf
    seepage = scale*potential_seep
    soil[i] += infiltration
    remain = max(0.,hh-evaporation-infiltration-seepage)
    width = outlet[i]
    discharge = 0.
    if width:
        downstream = stage_sw if width<0 else stage_se
        backpressure = max(0.,downstream-z[i])
        if remain>backpressure:
            discharge = min(remain,out_coef*abs(width)*(
                remain**1.5-backpressure**1.5)*dt/area)
    frac_a = tag_a[i]/hh if hh>0 else 0.
    frac_m = tag_m[i]/hh if hh>0 else 0.
    h[i] = remain-discharge
    tag_a[i] = frac_a*h[i]
    tag_m[i] = frac_m*h[i]
    accum[0,i] += evaporation
    accum[1,i] += infiltration
    accum[2,i] += seepage
    accum[3,i] += drain
    accum[6,i] += frac_a*evaporation
    accum[7,i] += frac_a*infiltration
    accum[8,i] += frac_a*seepage
    accum[11,i] += frac_m*evaporation
    accum[12,i] += frac_m*infiltration
    accum[13,i] += frac_m*seepage
    if width<0:
        accum[4,i] += discharge
        accum[9,i] += frac_a*discharge
        accum[14,i] += frac_m*discharge
    elif width>0:
        accum[5,i] += discharge
        accum[10,i] += frac_a*discharge
        accum[15,i] += frac_m*discharge
    if h[i]>=wet_threshold:
        hours = dt/3600.
        accum[16,i] += hours
        if recession:
            accum[17,i] += hours
        speed_flux=max(abs(qx[i]),abs(qy[i]))
        if i%cols:
            speed_flux=max(speed_flux,abs(qx[i-1]))
        if i>=cols:
            speed_flux=max(speed_flux,abs(qy[i-cols]))
        if h[i]<=shallow_threshold and speed_flux<=slow_threshold*h[i]:
            accum[18,i] += hours
        accum[20,i] += hours*frac_a
        accum[21,i] += hours*frac_m
    accum[19,i] = max(accum[19,i],h[i])
    if crest[i]:
        v = qy[i]*dx*dt
        accum[22,i] += max(0.,v)
        accum[23,i] += max(0.,-v)


@cuda.jit(cache=True)
def seed_mask(water, tag, mask):
    i = cuda.grid(1)
    if i<water.size and mask[i]:
        tag[i] = water[i]


def simulate(domain, config, scenario, forcing, snapshot, checkpoint, resume=None):
    if not cuda.is_available():
        raise RuntimeError('Submit the monsoon case to a CUDA allocation')
    clock = time.monotonic()
    dx = config['spacing_m']
    area = dx**2
    terrain = np.asarray(domain['terrain'],dtype='float32')
    shape = terrain.shape
    valid = np.isfinite(terrain)
    domain_area = float(valid.sum()*area)
    land = valid & ~domain['mapped_water']
    inlet_count = int(domain['inlet'].sum())
    if not inlet_count:
        raise ValueError('The detailed grid has no cells for inlet A')
    capacity = config['soil_capacity_mm']/1000.
    initial_h = np.asarray(domain['initial_depth'],dtype='float64') if 'initial_depth' not in scenario         else np.asarray(scenario['initial_depth'],dtype='float64')
    init_soil = np.where(land,capacity*scenario['initial_soil_fraction'],0.)
    event_end = scenario['event_end_s']
    tag_start = scenario.get('inlet_tag_start_s',0)
    tag_end = scenario.get('inlet_tag_end_s',0)
    checkpoint_step = config['checkpoint_hours']*3600
    checkpoints = set(range(int(checkpoint_step), int(forcing.duration)+1, int(checkpoint_step)))
    anchors = {0.,forcing.duration,event_end,tag_start,tag_end}
    anchors.update(x for x in range(0,int(forcing.duration)+1,3600))
    anchors.update(x for x in range(0,min(int(forcing.duration),3600)+1,600))
    anchors.update(x for x in (event_end+21600,event_end+86400,event_end+259200) if x<=forcing.duration)
    timeline = sorted(x for x in anchors | set(forcing.ends) | checkpoints if 0<=x<=forcing.duration)
    output_times = anchors | checkpoints
    defaults = {'h':initial_h, 'soil':init_soil}
    for key in ('tag_a','tag_m','qx','qy'):
        defaults[key] = np.zeros(shape,dtype='float64')
    metrics = np.zeros((len(FIELDS),terrain.size),dtype='float64')
    metrics[19] = initial_h.ravel()
    record = dict(time_s=0., steps=0, rain_m3=0., inlet_m3=0.,
                  inlet_tag_release_m3=0., moat_tag_release_m3=0., moat_tag_seeded=False)
    if resume:
        fields, state = resume
        defaults.update({k:fields[k] for k in defaults})
        metrics = fields['metrics']
        record.update(state)
    device = lambda a: cuda.to_device(np.ascontiguousarray(a).reshape(-1))
    v = {k:device(a) for k,a in defaults.items()}
    for key, a in [('z',terrain),('land',land),('inlet',domain['inlet']),
                   ('outlet',domain['outlet_width']),('crest',domain['crest']),('moat',domain['moat'])]:
        v[key] = device(a)
    sizes = terrain.size
    next_h,next_a,next_m,scale = (cuda.device_array(sizes,np.float64) for _ in range(4))
    accum = cuda.to_device(metrics)
    threads = native.TPB
    blocks = (sizes+threads-1)//threads
    stats = [cuda.device_array((7,blocks),np.float64)]
    while stats[-1].shape[1]>1:
        stats.append(cuda.device_array((7,(stats[-1].shape[1]+threads-1)//threads),np.float64))
    t = record['time_s']
    max_depth = max(.01,float(defaults['h'].max()))

    def state(with_flux=False):
        keys = ('h','tag_a','tag_m','soil','qx','qy') if with_flux else ('h','tag_a','tag_m')
        return {key:v[key].copy_to_host().reshape(shape) for key in keys}

    def report(save_checkpoint):
        nonlocal t
        if t==event_end and not record['moat_tag_seeded'] and scenario.get('tag_moat',True):
            seed_mask[blocks,threads](v['h'],v['tag_m'],v['moat'])
            record['moat_tag_release_m3'] = float(v['tag_m'].copy_to_host().sum()*area)
            record['moat_tag_seeded'] = True
        record['time_s'] = t
        if t in output_times:
            snapshot(record.copy(),state(),accum.copy_to_host())
        if save_checkpoint:
            fields=state(True)
            fields['metrics']=accum.copy_to_host()
            checkpoint(record.copy(),fields)

    if not resume:
        report(False)
    for stop in (x for x in timeline if x>t):
        interval = forcing.at(t)
        while stop-t>1e-8:
            dt = min(stop-t,config['max_step_s'],config['cfl']*dx/math.sqrt(9.80665*max_depth))
            mid = t+.5*dt
            q = interval.inflow(mid)
            rain = interval.rain_mm_h/3.6e6
            tag_source = tag_start<=mid<tag_end
            source_depth = q*dt/(area*inlet_count)
            record['rain_m3'] += rain*dt*domain_area
            record['inlet_m3'] += q*dt
            if tag_source:
                record['inlet_tag_release_m3'] += q*dt
            native.momentum[blocks,threads](v['z'],v['h'],v['qx'],v['qy'],shape[1],dt,dx,config['manning_n'],1e-6)
            native.donor_scales[blocks,threads](v['h'],v['qx'],v['qy'],scale,shape[1],dt,dx)
            native.limit_faces[blocks,threads](v['qx'],v['qy'],scale,shape[1])
            native.update[blocks,threads](
                v['z'],v['h'],v['tag_a'],v['qx'],v['qy'],next_h,next_a,
                shape[1],dt,dx,rain,0.,stats[0])
            moat_target = v['tag_m']
            if record['moat_tag_seeded']:
                advance_moat_tag[blocks,threads](v['h'],v['tag_m'],v['qx'],v['qy'],next_m,shape[1],dt/dx)
                moat_target = next_m
            sw = -1.e6 if interval.tailwater_sw_m is None else interval.tailwater_sw_m
            se = -1.e6 if interval.tailwater_se_m is None else interval.tailwater_se_m
            decay = -math.expm1(-dt/(3600*config['soil_drainage_hours'])) if scenario.get('soil_active',True) else 0.
            close_step[blocks,threads](
                v['z'],next_h,next_a,moat_target,v['qx'],v['qy'],v['soil'],v['land'],v['inlet'],
                v['outlet'],v['crest'],accum,shape[1],dx,dt,sw,se,source_depth,tag_source,t>=event_end,
                interval.potential_evap_mm_day*dt/86400000.,capacity,decay,
                config['land_infiltration_mm_hr']*dt/3.6e6,config['mapped_water_seepage_mm_hr']*dt/3.6e6,
                config['outfall_coefficient'],config['wet_depth_m'],config['shallow_depth_m'],
                config['slow_velocity_m_s'])
            for src,dst in zip(stats,stats[1:]):
                native.reduce_diagnostics[dst.shape[1],threads](src,dst)
            max_depth = max(.01,float(stats[-1].copy_to_host()[4,0])+source_depth)
            if not math.isfinite(max_depth):
                raise ValueError('Solver produced a nonfinite depth')
            v['h'],next_h = next_h,v['h']
            v['tag_a'],next_a = next_a,v['tag_a']
            if record['moat_tag_seeded']:
                v['tag_m'],next_m = next_m,v['tag_m']
            t += dt
            record['steps'] += 1
        t = stop
        report(t in checkpoints)
        if t in output_times:
            print(f"{scenario['id']}  {t/3600:.2f} / {forcing.duration/3600:.2f} h  {record['steps']:,} steps  {time.monotonic()-clock:.0f} s",flush=True)
    fields = state(True)
    diagnostic = accum.copy_to_host().reshape((len(FIELDS),*shape))
    sums={k:float(diagnostic[i].sum()*area) for i,k in enumerate(FIELDS[:16])}
    water = {'initial':float(initial_h.sum()*area), 'rain':record['rain_m3'],
             'inlet':record['inlet_m3'], 'final':float(fields['h'].sum()*area)}
    water.update({k:sums[k] for k in ('evaporation','infiltration','seepage','southwest_outfall','southeast_outfall')})
    soil = {'initial':float(init_soil.sum()*area), 'transfer_in':water['infiltration'],
            'drainage':sums['soil_drainage'], 'final':float(fields['soil'].sum()*area)}
    soil['residual'] = soil['initial']+soil['transfer_in']-soil['drainage']-soil['final']
    water['residual'] = sum(water[k] for k in ('initial','rain','inlet'))-sum(v for k,v in water.items() if k not in ('initial','rain','inlet'))
    tags = {}
    for kind, field, key in [('inlet_tag','tag_a','inlet_tag_release_m3'),('moat_tag','tag_m','moat_tag_release_m3')]:
        budget = {'release':record[key], 'final':float(fields[field].sum()*area)}
        budget.update({k:sums[f'{kind}_{k}'] for k in ('evaporation','infiltration','seepage','southwest_outfall','southeast_outfall')})
        budget['residual'] = budget['release']-sum(v for k,v in budget.items() if k!='release')
        tags[kind] = budget
    for name,budget,volume in [('surface',water,water['initial']+water['rain']+water['inlet']),
                               ('soil',soil,soil['initial']+soil['transfer_in']),
                               *[(k,v,v['release']) for k,v in tags.items()]]:
        if not all(math.isfinite(v) for v in budget.values()) or abs(budget['residual'])>max(1e-7,1e-6*volume):
            raise ValueError(f'{name} water balance fails: {budget}')
    fields.update(dict(zip(FIELDS,diagnostic)))
    return fields, {'water_m3':water,'soil_m3':soil,'tagged_m3':tags,
                    'wall_s_this_execution':time.monotonic()-clock,'steps':record['steps']}
