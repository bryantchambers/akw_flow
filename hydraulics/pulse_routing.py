"""Time-resolved, native-cell pulse experiment using the existing flow kernels.

Open boundaries are explicitly clamped perimeter cells, with all added/removed
water and tracer accounted for. These artificial control reservoirs are not
observations. Clean external water makes tracer exits absorbing (first exit).
"""
import time
import numpy as np
from . import native_grid as native


def curve(points, t):
    a=np.asarray(points,float)
    if a.ndim!=2 or a.shape[1]!=2 or len(a)<2 or not np.isfinite(a).all() or np.any(np.diff(a[:,0])<=0):
        raise ValueError('Use finite, strictly increasing forcing times')
    return float(np.interp(t,a[:,0],a[:,1]))


def groups(arrays):
    offsets=np.cumsum([0]+[len(a) for a in arrays]).astype('int32')
    return np.concatenate(arrays).astype('int32'),offsets


class RoutingPlan:
    def __init__(self,z,config,boundaries,source,zones,gauges):
        self.shape=z.shape;self.size=z.size;self.dx=float(config['spacing_m']);self.area=self.dx**2
        self.boundaries=boundaries;self.zones=zones;self.gauges=gauges;self.source=source
        self.interval=float(config['routing_interval_s']);self.snapshot_interval=float(config['snapshot_interval_s'])
        if min(self.interval,self.snapshot_interval)<=0:raise ValueError('Positive recording intervals required')
        self.bi,self.bo=groups([np.asarray(b['indices']) for b in boundaries])
        if len(set(self.bi.tolist()))!=len(self.bi):raise ValueError('Boundary cells must not overlap')
        rr,cc=np.unravel_index(self.bi,z.shape)
        if np.any((rr!=0)&(rr!=z.shape[0]-1)&(cc!=0)&(cc!=z.shape[1]-1)) or not np.isfinite(z.ravel()[self.bi]).all():
            raise ValueError('Stage boundary cells must be on the valid crop perimeter')
        self.bg=np.repeat(np.arange(len(boundaries)),np.diff(self.bo)).astype('int32')
        self.bed=z.ravel()[self.bi].astype(float)
        self.zi,self.zo=groups([np.asarray(zone['indices']) for zone in zones])
        if len(self.zi)!=self.size or len(set(self.zi.tolist()))!=self.size:raise ValueError('Zones must partition every native cell once')
        self.gi,self.go=groups([np.asarray(g['indices']) for g in gauges])
        self.orient=np.concatenate([np.full(len(g['indices']),g['orientation']) for g in gauges]).astype('int32')
        self.sign=np.concatenate([np.broadcast_to(g.get('sign',1),len(g['indices'])) for g in gauges]).astype(float)
        if np.any((self.orient!=0)&(self.orient!=1)) or np.any(abs(self.sign)!=1):raise ValueError('Invalid gauge orientation/sign')
        gr,gc=np.unravel_index(self.gi,z.shape)
        if np.any((self.orient==0)&(gc==z.shape[1]-1)) or np.any((self.orient==1)&(gr==z.shape[0]-1)):
            raise ValueError('Gauge face has no neighbour')
        self.si=np.asarray(source['indices'],dtype='int32')
        if not len(self.si) or len(set(self.si.tolist()))!=len(self.si) or np.intersect1d(self.si,self.bi).size:
            raise ValueError('A unique interior tracer source is required')
        if not 0<=source['start_s']<source['end_s']<=config['duration_s'] or source['mass_kg']<=0:raise ValueError('Invalid pulse')
        self.duration=float(config['duration_s']);self.injected=0.;self.records=[]
        self.events=sorted(set([0.,self.duration,source['start_s'],source['end_s']]+
            [float(x[0]) for b in boundaries for x in b['stage_m']]+
            [float(x[0]) for x in config.get('rainfall_series_mm_hr',[[0,0],[self.duration,0]])]))
        self.pi=np.asarray(config.get('monitor_indices',[int(self.si[len(self.si)//2])]),dtype='int32')
        if np.any(self.pi<0) or np.any(self.pi>=self.size):raise ValueError('Monitor outside grid')
        self.rain=config.get('rainfall_series_mm_hr',[[0,0],[self.duration,0]])
        for b in boundaries:curve(b['stage_m'],0)
        if min(x[1] for x in self.rain)<0:raise ValueError('Negative rain')
        curve(self.rain,0)
        self.bcum=np.zeros((len(self.bi),4));self.gcum=np.zeros((len(self.gi),4))
        self.bdelta=np.zeros_like(self.bcum)

    def stages(self,t):return np.asarray([curve(b['stage_m'],t) for b in self.boundaries])

    def timestep(self,t,maximum):
        future=[x for x in self.events if x>t+1e-8]
        next_record=(np.floor((t+1e-8)/self.interval)+1)*self.interval
        next_snapshot=(np.floor((t+1e-8)/self.snapshot_interval)+1)*self.snapshot_interval
        return min(maximum,self.duration-t,min(future,default=self.duration)-t,next_record-t,next_snapshot-t)

    def source_mass(self,t,dt):
        return self.source['mass_kg']*max(0.,min(t+dt,self.source['end_s'])-max(t,self.source['start_s']))/(self.source['end_s']-self.source['start_s'])

    def bind(self,z,h,m,qx,qy,gpu):
        self.gpu=gpu;self.z=z;self.h=h;self.m=m;self.qx=qx;self.qy=qy
        if gpu:
            from .pulse_routing_gpu import DeviceRecorder
            self.device=DeviceRecorder(self,h,m,qx,qy)

    def inject(self,t,dt):
        mass=self.source_mass(t,dt)
        if mass:
            if self.gpu:self.device.inject(mass)
            else:
                depth=self.h.ravel()[self.si];wet=depth>1e-6
                if not wet.any():raise ValueError('Tracer source became dry')
                # A known mass is mixed through the water actually present in
                # the source footprint; dry bank cells receive no tracer.
                self.m.ravel()[self.si[wet]]+=mass*depth[wet]/(depth[wet].sum()*self.area)
            self.injected+=mass

    def integrate(self,dt):
        if self.gpu:self.device.integrate(dt);return
        h=self.h.ravel();m=self.m.ravel();k=self.gi
        neighbour=k+np.where(self.orient==0,1,self.shape[1])
        q=np.where(self.orient==0,self.qx.ravel()[k],self.qy.ravel()[k])*self.dx
        donor=np.where(q>=0,k,neighbour)
        c=np.divide(m[donor],h[donor],out=np.zeros(len(k)),where=h[donor]>1e-12)
        flow=q*self.sign
        self.gcum+=dt*np.column_stack((np.maximum(flow,0),np.maximum(-flow,0),np.maximum(flow,0)*c,np.maximum(-flow,0)*c))

    def clamp(self,t):
        targets=np.maximum(0.,self.stages(t)[self.bg]-self.bed)
        if self.gpu:return self.device.clamp(targets)
        h=self.h.ravel();m=self.m.ravel();old=h[self.bi].copy();previous=m[self.bi].copy()
        difference=targets-old
        removed=np.where(difference<0,previous*np.divide(-difference,old,out=np.zeros_like(old),where=old>0),0)
        # Incoming external water has zero tracer concentration; material is not reset on inflow.
        h[self.bi]=targets;m[self.bi]=previous-removed
        self.bdelta[:]=np.column_stack((np.maximum(difference,0)*self.area,np.maximum(-difference,0)*self.area,np.zeros(len(old)),removed*self.area))
        self.bcum+=self.bdelta
        return self.bdelta.sum(axis=0)

    def measure(self,t,dt_last):
        if self.gpu:
            b,g,z=self.device.measure()
            point_depth=self.device.points()
        else:
            b=np.array([self.bcum[a:b].sum(axis=0) for a,b in zip(self.bo[:-1],self.bo[1:])])
            g=np.array([self.gcum[a:b].sum(axis=0) for a,b in zip(self.go[:-1],self.go[1:])])
            h=self.h.ravel();m=self.m.ravel();z=np.array([[h[self.zi[a:b]].sum()*self.area,m[self.zi[a:b]].sum()*self.area] for a,b in zip(self.zo[:-1],self.zo[1:])])
            point_depth=h[self.pi]
        record={'time_s':t,'last_dt_s':dt_last,'injected_mass_kg':self.injected,'boundary_cumulative':b.tolist(),'gauge_cumulative':g.tolist(),'zone_water_and_tracer':z.tolist(),
                'point_depth_m':point_depth.tolist(),'point_stage_m':(point_depth+self.z.ravel()[self.pi]).tolist()}
        self.records.append(record);return record


def simulate(z,initial_depth,config,plan,backend='cpu',snapshot=None,progress=None):
    """Same momentum/donor/update kernels, with controlled forcing and recording."""
    p=native.parameters(config);z=np.ascontiguousarray(z,dtype='float32');h=np.array(initial_depth,dtype=float,order='C')
    if z.shape!=h.shape or not np.isfinite(z).all() or np.any(h<0) or not np.isfinite(h).all():raise ValueError('Valid native terrain/depth required')
    m=np.zeros_like(h);initial=float(h.sum()*plan.area);gpu=backend=='gpu'
    if backend not in ('cpu','gpu'):raise ValueError('Explicit CPU/GPU backend required')
    qx=np.zeros_like(h);qy=np.zeros_like(h);started=time.monotonic()
    if gpu:
        if not native.gpu_available():raise RuntimeError('Allocated CUDA GPU required')
        from numba import cuda
        from . import native_gpu as kernels
        device=cuda.get_current_device();device_name=device.name.decode() if isinstance(device.name,bytes) else str(device.name)
        dz=cuda.to_device(z.ravel());dh=cuda.to_device(h.ravel());dm=cuda.to_device(m.ravel())
        qx=cuda.to_device(qx.ravel());qy=cuda.to_device(qy.ravel());hn=cuda.device_array(h.size,np.float64);mn=cuda.device_array(h.size,np.float64);scale=cuda.device_array(h.size,np.float64)
        blocks=(h.size+kernels.TPB-1)//kernels.TPB;stats_arrays=[cuda.device_array((7,blocks),np.float64)]
        while stats_arrays[-1].shape[1]>1:stats_arrays.append(cuda.device_array((7,(stats_arrays[-1].shape[1]+255)//256),np.float64))
        plan.bind(z,dh,dm,qx,qy,True)
    else:
        from numba import set_num_threads
        set_num_threads(int(config.get('threads',2)));hn=np.empty_like(h);mn=np.empty_like(m);scale=np.empty_like(h);stats_array=np.zeros((h.shape[0],7));plan.bind(z,h,m,qx,qy,False)
    first=plan.clamp(0);initial+=float(first[0]-first[1]);plan.bcum[:]=0
    if gpu:plan.device.reset_boundary_counters()
    t=0.;steps=0;rain=0.;infil=0.;mloss=0.;maxh=max(float(h.max()),float(np.max(plan.stages(0)[plan.bg]-plan.bed)),0.)
    plan.measure(0,0)
    def fields():
        return (dh.copy_to_host().reshape(z.shape),dm.copy_to_host().reshape(z.shape)) if gpu else (h,m)
    if snapshot:snapshot(0,*fields())
    last_progress=time.monotonic()
    next_record=plan.interval;next_snapshot=plan.snapshot_interval
    while t<p['duration_s']-1e-8:
        dt=plan.timestep(t,min(p['dt_max_s'],p['cfl']*p['spacing_m']/np.sqrt(native.G*max(maxh,1e-6))))
        if dt<1e-9:raise ValueError('Routing timestep collapsed')
        rainrate=curve(plan.rain,t+dt/2)/3.6e6
        plan.inject(t,dt)
        if gpu:
            kernels.momentum[blocks,256](dz,dh,qx,qy,z.shape[1],dt,p['spacing_m'],p['manning_n'],p['dry_depth_m'])
            kernels.donor_scales[blocks,256](dh,qx,qy,scale,z.shape[1],dt,p['spacing_m']);kernels.limit_faces[blocks,256](qx,qy,scale,z.shape[1])
            plan.integrate(dt)
            kernels.update[blocks,256](dz,dh,dm,qx,qy,hn,mn,z.shape[1],dt,p['spacing_m'],rainrate,p['infiltration_mm_hr']/3.6e6,stats_arrays[0])
            for a,b in zip(stats_arrays,stats_arrays[1:]):kernels.reduce_diagnostics[b.shape[1],256](a,b)
            stats=stats_arrays[-1].copy_to_host()[:,0];dh,hn=hn,dh;dm,mn=mn,dm;plan.h=dh;plan.m=dm;plan.device.h=dh;plan.device.m=dm
        else:
            native.momentum(z,h,qx,qy,dt,p['spacing_m'],p['manning_n'],p['dry_depth_m']);native.donor_scales(h,qx,qy,scale,dt,p['spacing_m']);native.limit_faces(qx,qy,scale)
            plan.integrate(dt);native.update(z,h,m,qx,qy,hn,mn,dt,p['spacing_m'],rainrate,p['infiltration_mm_hr']/3.6e6,stats_array)
            stats=stats_array.sum(axis=0);stats[4]=stats_array[:,4].max();h,hn=hn,h;m,mn=mn,m;plan.h=h;plan.m=m
        t+=dt;steps+=1;delta=plan.clamp(t)
        maxh=max(float(stats[4]),float(np.max(plan.stages(t)[plan.bg]-plan.bed)),0.)
        rain+=rainrate*dt*z.size*plan.area;infil+=float(stats[2]*plan.area);mloss+=float(stats[3]*plan.area)
        if steps>config.get('max_steps',1000000):raise ValueError('Routing step limit')
        if t>=next_record-1e-8 or t>=p['duration_s']-1e-8:
            plan.measure(t,dt)
            while next_record<=t+1e-8:next_record+=plan.interval
        if snapshot and (t>=next_snapshot-1e-8 or t>=p['duration_s']-1e-8):
            snapshot(t,*fields())
            while next_snapshot<=t+1e-8:next_snapshot+=plan.snapshot_interval
        if progress and time.monotonic()-last_progress>=10:progress({'time_s':t,'duration_s':p['duration_s'],'steps':steps,'wall_s':time.monotonic()-started});last_progress=time.monotonic()
    h,m=fields();b=np.array(plan.records[-1]['boundary_cumulative']).sum(axis=0)
    final=float(h.sum()*plan.area);mass=float(m.sum()*plan.area)
    result={'depth':h,'mass_per_area':m,'records':plan.records,'steps':steps,'execution':{'backend':backend,'device':device_name if gpu else None,'wall_s':time.monotonic()-started},
        'water_budget':{'initial_m3':initial,'rain_m3':rain,'boundary_in_m3':b[0],'boundary_out_m3':b[1],'infiltration_m3':infil,'final_m3':final,'residual_m3':initial+rain+b[0]-b[1]-infil-final},
        'tracer_budget':{'injected_kg':plan.injected,'boundary_out_kg':b[3],'infiltration_kg':mloss,'final_kg':mass,'residual_kg':plan.injected-b[3]-mloss-mass}}
    if gpu:result['qx']=qx.copy_to_host().reshape(z.shape);result['qy']=qy.copy_to_host().reshape(z.shape);result['momentum_depth']=hn.copy_to_host().reshape(z.shape)
    else:result['qx']=qx.copy();result['qy']=qy.copy();result['momentum_depth']=hn.copy()
    return result
