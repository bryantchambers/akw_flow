#!/usr/bin/env python3
"""Build private hydrograph, tracer and storage review artifacts from saved runs."""
import argparse,csv,json,sys
from pathlib import Path
from xml.sax.saxutils import escape
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import LogNorm
from matplotlib.patches import Rectangle
from reportlab.platypus import SimpleDocTemplate,Paragraph,Image,PageBreak,Table,TableStyle
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.pagesizes import landscape,A4
from reportlab.lib import colors
ROOT=Path(__file__).resolve().parents[1];BASE=ROOT/'assets/private/water_system'
sys.path.insert(0,str(ROOT))
from hydraulics.tracer_response import interval_response


def load_cases(run):
    cases=[]
    for name in ('control','stage_pulse','timestep_check'):
        path=run/name
        cases.append({'name':name,'summary':json.loads((path/'summary.json').read_text()),'routing':json.loads((path/'routing.json').read_text())})
    times=np.array([r['time_s'] for r in cases[0]['routing']['records']])
    for case in cases:
        other=np.array([r['time_s'] for r in case['routing']['records']])
        if len(other)!=len(times) or np.any(np.diff(other)<=1e-8) or not np.allclose(other,times,rtol=0,atol=1e-8):
            raise ValueError('Case observations must have matching, unique simulated times')
    return cases


def export_csv(case,out):
    d=case['routing'];records=d['records'];rows=[]
    for i,r in enumerate(records):
        dt=r['time_s']-records[i-1]['time_s'] if i else 0
        row={'time_s':r['time_s'],'injected_kg':r['injected_mass_kg']}
        for key,names in [('boundary_cumulative',d['boundaries']),('gauge_cumulative',d['gauges'])]:
            v=np.array(r[key]);prior=np.array(records[i-1][key]) if i else v
            rates=(v-prior)/dt if dt else np.zeros_like(v)
            for j,name in enumerate(names):
                for k,label in enumerate(['positive_water_m3','negative_water_m3','positive_tracer_kg','negative_tracer_kg']):row[name+'__cumulative_'+label]=v[j,k]
                # Boundary positive/negative = external inflow/outflow; gauge = oriented face direction.
                row[name+'__interval_net_m3_s']=rates[j,0]-rates[j,1]
                row[name+'__interval_positive_m3_s']=rates[j,0];row[name+'__interval_negative_m3_s']=rates[j,1]
                row[name+'__interval_positive_tracer_kg_s']=rates[j,2];row[name+'__interval_negative_tracer_kg_s']=rates[j,3]
                row[name+'__positive_flow_weighted_concentration_kg_m3']=rates[j,2]/rates[j,0] if rates[j,0]>0 else ''
                row[name+'__negative_flow_weighted_concentration_kg_m3']=rates[j,3]/rates[j,1] if rates[j,1]>0 else ''
        for name,v in zip(d['zones'],r['zone_water_and_tracer']):row[name+'__volume_m3']=v[0];row[name+'__tracer_kg']=v[1]
        for j,v in enumerate(r['point_stage_m']):row[f'monitor_{j}__stage_m']=v
        rows.append(row)
    with (out/(case['name']+'_hydrographs.csv')).open('w') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    return rows


def plot_breakthrough(meta,cases,out):
    """Show prescribed inputs, hydraulic response and material recovery separately."""
    fig,axes=plt.subplots(2,3,figsize=(16,8),layout='constrained')
    cfg=meta['configuration'];r=interval_response(cases[1]['routing']);t=r['times_s'];tm=r['midpoint_s']/60
    offsets=np.asarray(cfg['upstream_stage_offset_m'])
    axes[0,0].plot(offsets[:,0]/60,offsets[:,1],color='#c45e28');axes[0,0].set(title='Input 1: prescribed water-level pulse',ylabel='Upstream stage increment (m)')
    axes[0,1].stairs(r['input_mass_rate_kg_s'],t/60,color='#712e98',fill=True,alpha=.65);axes[0,1].set(title='Input 2: 1 kg tracer over 30 seconds',ylabel='Injected tracer (kg/s)',xlim=(9,13))
    control=interval_response(cases[0]['routing']);delta=(r['gauge_forward_water_m3_s']-r['gauge_reverse_water_m3_s'])-(control['gauge_forward_water_m3_s']-control['gauge_reverse_water_m3_s'])
    axes[0,2].plot(tm,delta[:,0],label='First canal transect',color='#c45e28');axes[0,2].plot(tm,delta[:,1],label='Second canal transect',color='#267d89');axes[0,2].set(title='Hydraulic response: pulse minus control',ylabel='Discharge change (m³/s)');axes[0,2].legend(fontsize=8)
    summaries={};curves=[]
    for case in cases:
        response=interval_response(case['routing']);c=response['gauge_forward_concentration_kg_m3'][:,0]
        summaries[case['name']]={'injected_mass_kg':response['injected_mass_kg'],'input_peak_rate_kg_s':float(response['input_mass_rate_kg_s'].max()),
            'gauges':{name:{'gross_forward_crossing_fraction':float(response['gross_forward_crossing_fraction'][j]),
                           'peak_interval_forward_mass_flux_kg_s':float(response['gauge_forward_mass_kg_s'][:,j].max()),
                           'peak_interval_forward_concentration_kg_m3':float(np.nanmax(response['gauge_forward_concentration_kg_m3'][:,j])) if np.isfinite(response['gauge_forward_concentration_kg_m3'][:,j]).any() else None}
                      for j,name in enumerate(case['routing']['gauges'])},
            'exit_recovery_fraction':float(response['exit_recovery_fraction'][-1]),'normalization':'Known injected mass; no rescaling to recovered mass',
            'interpretation':'No resolved downstream tracer breakthrough; tiny first-transect values are not established physical arrival or calibrated dispersion.'}
        curves.append(c)
    peak=max([float(np.nanmax(c)) for c in curves if np.isfinite(c).any()]+[0.]);floor=max(peak*1e-8,1e-300)
    for case,c,colour,style in zip(cases,curves,['#267d89','#c45e28','#773b99'],['-','-','--']):
        visible=np.where(c>=floor,c,np.nan)
        if np.isfinite(visible).any():axes[1,0].plot(tm,visible,color=colour,ls=style,label=case['name'].replace('_',' '))
    if peak>0:axes[1,0].set_yscale('log');axes[1,0].set_ylim(floor,peak*3)
    else:axes[1,0].set_ylim(0,1)
    axes[1,0].set(title='First-transect concentration: tiny raw tail',ylabel='Flow-weighted tracer (kg/m³)',xlim=(0,cfg['duration_s']/60))
    axes[1,0].text(.03,.95,f'Peak only {peak:.2e} kg/m³\nMagnified diagnostic, not resolved arrival',transform=axes[1,0].transAxes,va='top',fontsize=8,bbox={'facecolor':'white','alpha':.9,'edgecolor':'none'})
    if peak>0:axes[1,0].legend(fontsize=8,loc='lower right')
    mass0=r['injected_mass_kg'];axes[1,1].stairs(r['input_mass_rate_kg_s']/mass0,t/60,color='#777',ls='--',label='Injected pulse / injected mass')
    axes[1,1].plot(tm,r['gauge_forward_mass_kg_s'][:,0]/mass0,color='#c45e28',label='First transect / injected mass')
    axes[1,1].plot(tm,r['normalized_exit_rate_per_s'],color='#267d89',ls=':',label='Crop exits / injected mass')
    axes[1,1].set(title='Mass-flux response on a common scale',ylabel='Normalized tracer rate (s⁻¹)');axes[1,1].legend(fontsize=7,loc='upper right')
    fraction=summaries['stage_pulse']['gauges']['canal_row_256']['gross_forward_crossing_fraction']
    axes[1,1].text(.03,.48,f'First-section gross crossing: {fraction:.2e} of dose\nCrop export: 0; no usable outlet E(t)',transform=axes[1,1].transAxes,fontsize=8,bbox={'facecolor':'white','alpha':.9,'edgecolor':'none'})
    records=cases[1]['routing']['records'];retained=np.array([np.array(x['zone_water_and_tracer'])[:,1].sum() for x in records])/mass0
    axes[1,2].plot(t/60,retained,color='#712e98',label='Mass still in domain / dose');axes[1,2].plot(t/60,r['exit_recovery_fraction'],color='#267d89',label='Mass exported / dose')
    axes[1,2].set(title='Accounting: stored mass is a step, not a pulse',ylabel='Fraction of injected mass',ylim=(-.03,1.07));axes[1,2].legend(fontsize=8)
    for ax in axes.flat:ax.set_xlabel('Simulation time (min)');ax.grid(alpha=.2)
    fig.suptitle('Injection is visible; absence of downstream breakthrough is not dilution destroying the tracer')
    fig.savefig(out/'input_and_breakthrough.png',dpi=160);plt.close(fig)
    return summaries


def connected_benchmark(out):
    """A small CPU verification example, explicitly unrelated to Angkor terrain."""
    from hydraulics.pulse_routing import RoutingPlan,simulate
    z=np.zeros((1,25),np.float32);h=np.linspace(.25,.2,25)[None,:]
    cfg={'spacing_m':.5,'duration_s':150.,'dt_max_s':.01,'manning_n':.05,'threads':1,
         'routing_interval_s':.1,'snapshot_interval_s':150.,'max_steps':100000}
    boundaries=[{'id':'inlet','indices':[0],'stage_m':[[0,.25],[150,.25]]},
                {'id':'outlet','indices':[24],'stage_m':[[0,.2],[150,.2]]}]
    source={'indices':[3,4],'start_s':31.,'end_s':32.,'mass_kg':.001}
    gauges=[{'id':f'section_{i}','orientation':0,'indices':[i]} for i in [7,14,21]]
    plan=RoutingPlan(z,cfg,boundaries,source,[{'id':'channel','indices':np.arange(25)}],gauges)
    result=simulate(z,h,cfg,plan,'cpu')
    routing={'records':result['records'],'gauges':[g['id'] for g in gauges]}
    response=interval_response(routing);recovery=float(response['exit_recovery_fraction'][-1])
    if recovery<.99 or abs(result['tracer_budget']['residual_kg'])>1e-10:
        raise ValueError('Connected-channel benchmark failed mass-recovery acceptance')
    t=response['times_s']-31.;tm=response['midpoint_s']-31.
    fig,axes=plt.subplots(2,2,figsize=(12,7),layout='constrained')
    axes[0,0].stairs(response['input_mass_rate_kg_s'],t,color='#712e98',fill=True,alpha=.7)
    axes[0,0].set(title='Known input: 1 gram over 1 second',ylabel='Tracer input (kg/s)',xlim=(-2,5))
    for j,label in enumerate(['Near receiver','Middle receiver','Far receiver']):
        axes[0,1].plot(tm,response['gauge_forward_concentration_kg_m3'][:,j],label=label)
    axes[0,1].set(title='Concentration breakthrough along connected reach',ylabel='Flow-weighted C(t) (kg/m³)',xlim=(-2,65));axes[0,1].legend(fontsize=8)
    axes[1,0].plot(tm,response['normalized_exit_rate_per_s'],color='#267d89')
    axes[1,0].set(title='Outlet mass-flux response / known injected mass',ylabel='Normalized export (s⁻¹)',xlim=(-2,100))
    axes[1,1].plot(t,response['exit_recovery_fraction'],color='#267d89');axes[1,1].axhline(1,color='#777',ls='--',lw=.8)
    axes[1,1].set(title=f'Cumulative crop-exit recovery: {100*recovery:.3f}%',ylabel='Exported / injected mass',ylim=(-.02,1.05),xlim=(-2,120))
    for ax in axes.flat:ax.set_xlabel('Time since injection starts (s)');ax.grid(alpha=.2)
    fig.suptitle('SYNTHETIC CPU VERIFICATION — 25 wet cells at 0.5 m; not Angkor geometry or a site prediction')
    fig.savefig(out/'connected_benchmark.png',dpi=160);plt.close(fig)
    summary={'type':'synthetic connected-channel CPU verification; not Angkor data','configuration':cfg,'source':source,
             'tracer_budget':result['tracer_budget'],'water_budget':result['water_budget'],'exit_recovery_fraction':recovery,
             'execution':result['execution'],'interpretation':'Finite-pulse breakthrough under fixed stage controls; numerical spreading present, not a calibrated dispersion experiment or deconvolved ideal RTD.'}
    (out/'connected_benchmark.json').write_text(json.dumps(summary,indent=2))
    with (out/'connected_benchmark.csv').open('w') as f:
        writer=csv.writer(f);writer.writerow(['time_since_injection_s','input_rate_kg_s','near_C_kg_m3','middle_C_kg_m3','far_C_kg_m3','normalized_exit_rate_per_s','cumulative_exit_fraction'])
        for i in range(len(tm)):writer.writerow([tm[i],response['input_mass_rate_kg_s'][i],*response['gauge_forward_concentration_kg_m3'][i],response['normalized_exit_rate_per_s'][i],response['exit_recovery_fraction'][i+1]])
    return summary


def plot_curves(cases,out):
    fig,axes=plt.subplots(2,2,figsize=(13,8),layout='constrained')
    styles={'control':('#257b86','-'),'stage_pulse':('#bd642c','-'),'timestep_check':('#773b99','--')}
    for c in cases:
        records=c['routing']['records'];t=np.array([r['time_s'] for r in records]);dt=np.diff(t);colour,ls=styles[c['name']]
        label=c['name'].replace('_',' ');b=np.array([r['boundary_cumulative'] for r in records]);g=np.array([r['gauge_cumulative'] for r in records]);z=np.array([r['zone_water_and_tracer'] for r in records])
        axes[0,0].plot(t[1:]/60,np.diff(b[:,0,0]-b[:,0,1])/dt,color=colour,ls=ls,label=label)
        axes[0,1].plot(t[1:]/60,np.diff(g[:,0,0]-g[:,0,1])/dt,color=colour,ls=ls,label=label)
        axes[1,0].plot(t/60,z[:,1,0]-z[0,1,0],color=colour,ls=ls,label=label)
        injected=np.array([r['injected_mass_kg'] for r in records]);remaining=z[:,:,1].sum(axis=1)
        axes[1,1].plot(t/60,remaining,color=colour,ls=ls,label=label)
    for ax,title,ylabel in zip(axes.flat,['Upstream boundary exchange','First mapped-channel transect','Cropped moat: change in stored water','Tracer remaining inside the test domain'],['Net external inflow (m³/s)','Southward discharge (m³/s)','Volume change (m³)','Tracer mass (kg)']):
        ax.set(title=title,xlabel='Simulation time (min)',ylabel=ylabel);ax.grid(alpha=.2);ax.axvspan(11,11.5,color='#68a970',alpha=.15)
    axes[0,0].legend(fontsize=9);axes[1,1].set_ylim(-.03,1.08)
    fig.suptitle('Native 0.5 m pulse test | stage pulse: 10–20 min, peak +0.15 m at 15 min | tracer: 11–11.5 min')
    fig.savefig(out/'hydrographs.png',dpi=150);plt.close(fig)
    fig,axes=plt.subplots(1,2,figsize=(12,4),layout='constrained')
    for c in cases:
        r=c['routing']['records'];t=np.array([x['time_s'] for x in r])/60;z=np.array([x['zone_water_and_tracer'] for x in r]);b=np.array([x['boundary_cumulative'] for x in r]);colour,ls=styles[c['name']]
        axes[0].plot(t,z[:,1,1],color=colour,ls=ls,label=c['name'].replace('_',' '));axes[1].plot(t,b[:,:,3].sum(axis=1),color=colour,ls=ls)
    axes[0].set(title='Tracer reaching the cropped moat',xlabel='Simulation time (min)',ylabel='Mass present in moat segment (kg)');axes[0].legend(fontsize=8)
    axes[1].set(title='Tracer exported through all crop boundaries',xlabel='Simulation time (min)',ylabel='Cumulative first-exit mass (kg)')
    for ax in axes:ax.grid(alpha=.2)
    fig.savefig(out/'tracer_recovery.png',dpi=150);plt.close(fig)


def pulse_response(run,cases,out):
    a,b=cases[:2];ra=a['routing']['records'];rb=b['routing']['records'];t=np.array([r['time_s'] for r in ra]);dt=np.diff(t)
    ga=np.array([r['gauge_cumulative'] for r in ra]);gb=np.array([r['gauge_cumulative'] for r in rb])
    qa=np.diff(ga[:,:,0]-ga[:,:,1],axis=0)/dt[:,None];qb=np.diff(gb[:,:,0]-gb[:,:,1],axis=0)/dt[:,None]
    za=np.array([r['zone_water_and_tracer'] for r in ra]);zb=np.array([r['zone_water_and_tracer'] for r in rb])
    fig,axes=plt.subplots(2,2,figsize=(12,7),layout='constrained')
    axes[0,0].plot(t[1:]/60,(qb-qa)[:,0],color='#bd642c');axes[0,0].set(title='Pulse minus control: first canal section',ylabel='Δ discharge (m³/s)')
    axes[0,1].plot(t[1:]/60,(qb-qa)[:,1],color='#257b86');axes[0,1].set(title='Pulse minus control: second canal section',ylabel='Δ discharge (m³/s)');axes[0,1].ticklabel_format(axis='y',style='sci',scilimits=(0,0))
    axes[1,0].plot(t/60,zb[:,1,0]-za[:,1,0],color='#257b86');axes[1,0].set(title='Pulse minus control: cropped moat',ylabel='Δ stored water (m³)')
    displacements={}
    for c in cases[:2]:
        times=[];centers=[]
        for snap in c['routing']['snapshots']:
            if snap['time_s']<720:continue
            m=np.load(run/c['name']/snap['file'])['mass_per_area'].astype(float);rr,cc=np.indices(m.shape)
            if m.sum()<=0:continue
            times.append(snap['time_s']/60);centers.append([(m*rr).sum()/m.sum(),(m*cc).sum()/m.sum()])
        centers=np.array(centers);dist=np.linalg.norm(centers-centers[0],axis=1)*.5
        axes[1,1].plot(times,dist,label=c['name'].replace('_',' '));displacements[c['name']]=float(dist[-1])
    axes[1,1].set(title='Tracer centroid movement since 12 min',ylabel='Straight-line displacement (m)');axes[1,1].legend(fontsize=8)
    for ax in axes.flat:ax.set_xlabel('Simulation time (min)');ax.grid(alpha=.2)
    fig.suptitle('Matched-control differences separate the imposed pulse from shared initial relaxation')
    fig.savefig(out/'pulse_response.png',dpi=150);plt.close(fig)
    check=cases[2]['routing']['records'];zc=np.array([r['zone_water_and_tracer'] for r in check]);gc=np.array([r['gauge_cumulative'] for r in check])
    qc=np.diff(gc[:,:,0]-gc[:,:,1],axis=0)/dt[:,None]
    aa=np.load(run/'stage_pulse/final.npz')['mass_per_area'];bb=np.load(run/'timestep_check/final.npz')['mass_per_area'];rr,cc=np.indices(aa.shape)
    from scipy.ndimage import label
    domain=np.load(run/'domain.npz');wet_paths={}
    for name in ['control','stage_pulse']:
        depth=np.load(run/name/'final.npz')['depth'];wet_paths[name]={}
        for threshold in [1e-6,.01]:
            components,_=label(depth>threshold);source_ids=np.unique(components.ravel()[domain['source_indices']]);source_ids=source_ids[source_ids>0]
            count=int(np.count_nonzero(np.isin(components[domain['labels']==1],source_ids)))
            wet_paths[name][str(threshold)]={'moat_cells_in_source_wet_components':count,'continuous_wet_cell_path':count>0}
    def centroid(m):return np.array([(m*rr).sum()/m.sum(),(m*cc).sum()/m.sum()])
    return {'maximum_absolute_canal_discharge_difference_m3_s':dict(zip(a['routing']['gauges'][:2],np.max(abs(qb-qa),axis=0)[:2].tolist())),
            'maximum_absolute_moat_volume_difference_m3':float(np.max(abs(zb[:,1,0]-za[:,1,0]))),
            'maximum_moat_volume_timestep_difference_m3':float(np.max(abs(zb[:,1,0]-zc[:,1,0]))),
            'maximum_canal_discharge_timestep_difference_m3_s':dict(zip(a['routing']['gauges'][:2],np.max(abs(qb-qc),axis=0)[:2].tolist())),
            'centroid_displacement_since_12min_m':displacements,
            'final_wet_path_check':wet_paths,
            'tracer_timestep_normalized_L1_mass_difference':float(abs(aa-bb).sum()*.25),
            'tracer_timestep_centroid_difference_m':float(np.linalg.norm(centroid(aa)-centroid(bb))*.5)}


def plot_maps(run,meta,out):
    d=np.load(run/'domain.npz');z=d['terrain'];labels=d['labels'];h=d['initial_depth'];tf=meta['transform'];dx=tf[0];x0=tf[2];y1=tf[5];extent=[x0,x0+z.shape[1]*dx,y1-z.shape[0]*dx,y1]
    source=np.zeros(z.shape,bool);source.ravel()[d['source_indices']]=True
    rr,cc=np.nonzero(source);source_center=(x0+(cc.mean()+.5)*dx,y1-(rr.mean()+.5)*dx)
    def context(ax):
        ax.imshow(z,extent=extent,cmap='Greys',vmin=20,vmax=26,alpha=.6)
        ax.contour(x0+(np.arange(z.shape[1])+.5)*dx,y1-(np.arange(z.shape[0])+.5)*dx,labels==1,levels=[.5],colors=['#087f91'],linewidths=.8)
        ax.scatter(*source_center,marker='*',s=100,c='#a42a82',edgecolors='white',linewidths=.7,label='Tracer source',zorder=5)
        ax.set(xlabel='UTM easting (m)',ylabel='UTM northing (m)');ax.ticklabel_format(style='plain',useOffset=False);ax.set_aspect('equal')
    fig,axes=plt.subplots(1,2,figsize=(12,6),layout='constrained')
    context(axes[0]);im=axes[0].imshow(h,extent=extent,cmap='Blues',vmin=0,vmax=.5,alpha=np.where(h>.001,.8,0));fig.colorbar(im,ax=axes[0],shrink=.65,label='Initial depth (m), clipped at 0.5 m');axes[0].set_title('Initial mapped-water assumption')
    context(axes[1]);water=labels==1;axes[1].imshow(np.ma.masked_where(~water,water),extent=extent,cmap='Blues',alpha=.2,vmin=0,vmax=1)
    for name,colour in [('north','#e08d30'),('east','#39915a'),('south','#39915a')]:
        rr,cc=np.unravel_index(d[name],z.shape);axes[1].plot(x0+(cc+.5)*dx,y1-(rr+.5)*dx,color=colour,lw=3,label=name+' stage boundary')
    for fraction in [.2,.4]:
        row=int(z.shape[0]*fraction);cols=np.flatnonzero(d['conduit'][row]);axes[1].plot(x0+(cols+.5)*dx,np.full(len(cols),y1-(row+.5)*dx),color='#d04e35',lw=3)
    axes[1].set_title('Reviewed mapped geometry and artificial controls');axes[1].legend(loc='lower right',fontsize=7)
    fig.suptitle('640 × 640 m native crop | cyan: cropped moat boundary; magenta star: fixed source footprint')
    fig.savefig(out/'domain_and_controls.png',dpi=160);plt.close(fig)
    for case in ['control','stage_pulse']:
        final=np.load(run/case/'final.npz');mass=final['mass_per_area'];depth=final['depth'];c=np.divide(mass,depth,out=np.zeros_like(mass),where=depth>=1e-6)
        fig,ax=plt.subplots(figsize=(7,6),layout='constrained');context(ax)
        im=ax.imshow(np.ma.masked_where(c<1e-8,c),extent=extent,cmap='magma',norm=LogNorm(vmin=1e-8,vmax=.1));fig.colorbar(im,ax=ax,shrink=.8,label='Tracer concentration (kg/m³); <10⁻⁸ hidden')
        ax.set_title(case.replace('_',' ')+': tracer at 60 min');fig.savefig(out/(case+'_final_tracer.png'),dpi=150);plt.close(fig)
    # Compact frames for the local dashboard. Display sampling does not alter the solver grid.
    route=json.loads((run/'stage_pulse/routing.json').read_text());frames=[]
    for snap in route['snapshots']:
        a=np.load(run/'stage_pulse'/snap['file']);depth=a['depth'];mass=a['mass_per_area'];concentration=np.divide(mass,depth,out=np.zeros_like(mass),where=depth>=1e-6)
        fig,ax=plt.subplots(figsize=(7,6),layout='constrained');context(ax)
        im=ax.imshow(np.ma.masked_where(concentration<1e-8,concentration),extent=extent,cmap='magma',norm=LogNorm(vmin=1e-8,vmax=.1));fig.colorbar(im,ax=ax,shrink=.8,label='Tracer (kg/m³); <10⁻⁸ hidden')
        ax.set_title(f"Stage-pulse case | {snap['time_s']/60:g} min | actual 0.5 m solver")
        file=f"frame_{int(round(snap['time_s'])):05d}.png";fig.savefig(out/file,dpi=100);plt.close(fig);frames.append({'time_s':snap['time_s'],'file':file})
    return frames


def zone_checks(cases):
    output={}
    for c in cases:
        d=c['routing'];r=d['records'];z=np.array([x['zone_water_and_tracer'] for x in r]);b=np.array([x['boundary_cumulative'] for x in r]);g=np.array([x['gauge_cumulative'] for x in r]);idx=d['gauges'].index('moat_internal_boundary')
        expected_v=z[0,1,0]+g[:,idx,1]-g[:,idx,0]+b[:,1:,0].sum(axis=1)-b[:,1:,1].sum(axis=1)
        expected_m=g[:,idx,3]-g[:,idx,2]-b[:,1:,3].sum(axis=1)
        v=float(np.max(abs(z[:,1,0]-expected_v)));m=float(np.max(abs(z[:,1,1]-expected_m)))
        output[c['name']]={'maximum_moat_water_residual_m3':v,'maximum_moat_tracer_residual_kg':m,'passed':v<1e-8*max(z[0,1,0],1) and m<1e-8}
    return output


def pdf_report(meta,cases,checks,out,findings,breakthrough=None,benchmark=None):
    s=getSampleStyleSheet();s['BodyText'].fontSize=10;s['BodyText'].leading=14;s['Heading1'].textColor=colors.HexColor('#155b61');story=[];width=landscape(A4)[0]-60
    def p(t):story.append(Paragraph(t,s['BodyText']))
    def h(t):story.append(Paragraph(t,s['Heading1']))
    def pic(name,w=width):
        from PIL import Image as PILImage
        with PILImage.open(out/name) as im:pw,ph=im.size
        factor=min(w/pw,370/ph);return Image(str(out/name),width=pw*factor,height=ph*factor)
    h('Native 0.5 m pulse-routing test: first results')
    p('16 November 2026 | controlled numerical experiment in a 640 × 640 m canal/moat crop. These are computed routing results under stated assumptions; they are not validated historical, flood or contamination predictions.')
    p(f"Slurm {meta['slurm_job_id']} on NVIDIA A100. Three 60-minute model runs: constant-stage control; +0.15 m upstream stage pulse peaking at 15 min; and the same pulse with smaller timesteps. Every run receives 1 kg of conservative tracer over 11–11.5 min. Native terrain was not modified.")
    rows=[['Case','Exported tracer','Remaining tracer','Final fast-face warnings','GPU run time']]
    for c in cases:
        a=c['summary'];rows.append([c['name'].replace('_',' '),f"{a['exit_fraction']*100:.5g}%",f"{a['remaining_fraction']*100:.5g}%",str(a['final_high_froude_faces_depth_ge_1cm']),f"{a['execution']['wall_s']:.1f} s"])
    t=Table([[Paragraph(escape(x),s['BodyText']) for x in row] for row in rows],colWidths=[width*.23,width*.19,width*.19,width*.22,width*.17]);t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#e0eeec')),('GRID',(0,0),(-1,-1),.3,colors.HexColor('#aac4c1')),('VALIGN',(0,0),(-1,-1),'TOP')]));story.append(t)
    p('<b>Read the distinction:</b> a pressure/water-level disturbance can change a downstream hydrograph before tracer-bearing water arrives. Material retention is calculated from known injected mass, remaining mass and absorbing-boundary export, rather than from colour or velocity alone.')
    p('Release fractions not reached by the end are censored. The observation ends 49 minutes after injection begins (48.5 minutes after injection ends). A missing 10%, 50% or 90% exit time does not imply permanent or infinite residence.')
    p('<b>Connectivity finding:</b> in both final states, the source and moat share no continuous four-neighbour wet-cell path, at either the 1-micrometre or 1-centimetre depth threshold. This makes the result a test of an upstream retained pocket under the assumed heads, not a measured flushing time of a connected whole moat. Review the intervening bed/banks and starting water levels before historical or retention extrapolation. This final-state check does not exclude brief earlier connections.')
    p('<b>Timestep comparison:</b> '+escape(json.dumps(meta['timestep_comparison']))+'. Passes declared numerical tolerances: '+str(meta['timestep_check_passed'])+'. Two timesteps do not establish convergence or field accuracy.')
    p(f"The tracer spatial distributions also agree between timesteps: normalized L1 mass difference {findings['tracer_timestep_normalized_L1_mass_difference']*100:.4f}%; centroid difference {findings['tracer_timestep_centroid_difference_m']*1000:.3f} mm. This does not measure numerical diffusion from the fixed spatial grid.")
    p('<b>Control-volume checks:</b> '+escape(json.dumps(checks))+'. These use the complete rasterized moat interface plus explicit crop-stage exchanges, with no net-flow cancellation of gross exchange.')
    p('Files: per-case hydrograph CSVs; hydrographs.png; tracer_recovery.png; domain_and_controls.png; final tracer maps; time-indexed tracer frames; review.json. Full spatial NPZs and exact records are retained in the private run directory.')
    if breakthrough:
        story.append(PageBreak());h('Input pulse versus tracer breakthrough');story.append(pic('input_and_breakthrough.png'))
        p('The 30-second tracer input is 0.0333 kg/s. Its accumulation is the old retained-mass step to 1 kg, not a concentration breakthrough curve. The water-level pulse and tracer dose are separate inputs.')
        fraction=breakthrough['stage_pulse']['gauges']['canal_row_256']['gross_forward_crossing_fraction']
        p(f'Only {fraction:.3g} of the dose crosses the first transect; none reaches the second, moat or exits. The log panel magnifies a tiny numerical tail, not resolved physical arrival. Tracer stayed upstream rather than disappearing through dilution.')
        p('Flow-weighted C = tracer mass flux / water discharge in the same direction; zero-flow C is undefined. Export rate / known dose integrates to the recovered fraction, here zero. Do not rescale a tiny recovered curve to unit area and call it E(t). Finite input and changing flow also limit RTD inference. The next test needs nearer receivers on a verified wet throughflow path. <link href="https://water.usgs.gov/osw/pubs/disp/dispersion.html" color="blue">USGS tracer-response guidance</link>.')
    if benchmark:
        story.append(PageBreak());h('Verification example: what a connected-path response looks like');story.append(pic('connected_benchmark.png'))
        p(f"This is a separate synthetic CPU check, not Angkor terrain: 25 wet cells at 0.5 m, fixed inlet/outlet stages, and a 1-gram tracer dose over one second after 31 seconds of startup. Receivers show delayed and broadened concentration peaks. Outlet recovery reaches {benchmark['exit_recovery_fraction']*100:.3f}% of the known injected mass; tracer residual is {benchmark['tracer_budget']['residual_kg']:.3g} kg.")
        p('The tracer adds material without a hydraulic water-volume pulse, so a concentration spike does not require a discharge spike. Spreading here includes numerical diffusion from the upwind scheme. Its successful breakthrough verifies the recording/transport pipeline on a connected domain; it does not resolve archaeological connectivity or validate site-scale mixing. With a finite input, the normalized outlet curve is a pulse response, not a deconvolved ideal residence-time distribution.')
    story.append(PageBreak());h('Domain, source and explicit boundary assumptions');story.append(pic('domain_and_controls.png'))
    p(f"The main moat polygon is {meta['moat_polygon_fraction_in_crop']*100:.1f}% inside the crop; this is a segment, not the complete moat. North stage starts at {meta['north_stage_m']:.4f} m; east/south crop outlets are held at {meta['outlet_stage_m']:.4f} m. Datum and submerged bed remain unverified. Other crop edges are closed.")
    story.append(PageBreak());h('Hydrographs and storage through time');story.append(pic('hydrographs.png'))
    p('Discharge curves are 10-second interval means obtained from cumulative native-face transfers, not interpolated rainfall cases. The first channel transect covers the mapped channel footprint; it excludes overland flow outside that footprint. The complete moat interface is separately accounted for in its storage budget.')
    p('The control still shows oscillatory initial relaxation. Its moat oscillations should not be attributed to the imposed upstream pulse. The following matched differences isolate the incremental response under the same starting assumptions.')
    story.append(PageBreak());h('How far does this modest pulse propagate?');story.append(pic('pulse_response.png'))
    p(f"The first canal section changes by up to {findings['maximum_absolute_canal_discharge_difference_m3_s']['canal_row_256']:.4f} m³/s; the second changes by only {findings['maximum_absolute_canal_discharge_difference_m3_s']['canal_row_512']:.3g} m³/s. Maximum incremental moat storage is {findings['maximum_absolute_moat_volume_difference_m3']:.4f} m³. The response is strongly attenuated along this cropped canal under the assumed heads.")
    p(f"For scale, the smaller-timestep repeat changes moat volume by up to {findings['maximum_moat_volume_timestep_difference_m3']:.4f} m³, and second-section discharge by up to {findings['maximum_canal_discharge_timestep_difference_m3_s']['canal_row_512']:.3g} m³/s. Pulse effects smaller than this numerical variation are unresolved; do not interpret their precise values as a downstream hydraulic signal.")
    p('Centroid displacement is a material-distribution statistic, not particle path length or a complete travel time. Inspect the intervening terrain/bank profile and submerged bed before interpreting this attenuation as historical disconnection or increasing the imposed head to force a connection.')
    story.append(PageBreak());h('Tracer arrival, retention and outlet recovery');story.append(pic('tracer_recovery.png'))
    p('Near-zero curves should be read with their axis scale. Transport is conservative upwind advection with numerical diffusion; no calibrated physical dispersion is included. This test does not calculate water age or a full residence-time distribution beyond its finite observation period.')
    story.append(PageBreak());h('Where the tracer is after one model hour')
    story.append(Table([[pic('control_final_tracer.png',width/2),pic('stage_pulse_final_tracer.png',width/2)]],colWidths=[width/2,width/2]))
    p('Both maps use the same concentration scale; the terrain remains unchanged. Source is the magenta star, and cyan outlines the cropped moat. Long residence and high tracer concentration here depend on the chosen source, hypothetical stages, missing bathymetry and numerical mixing. They are not bacterial hotspots.')
    p('Next acceptance work: assess waveforms and spatial retention against field/reconstructed elevations and appropriate independent hydraulics, inspect fast-flow faces, and determine whether longer observation or alternative boundary hypotheses are justified. Do not extrapolate unresolved exits or infer buried structures from this test.')
    def footer(c,d):c.setFont('Helvetica',8);c.drawString(30,14,'Private research derivative | controlled routing experiment | not field validated');c.drawRightString(landscape(A4)[0]-30,14,str(d.page))
    path=out/'Pulse_routing_test_results.pdf';SimpleDocTemplate(str(path),pagesize=landscape(A4),leftMargin=30,rightMargin=30,topMargin=25,bottomMargin=28,title='Native 0.5 m pulse-routing test').build(story,onFirstPage=footer,onLaterPages=footer)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--run',type=Path);args=parser.parse_args()
    run=args.run or BASE/'pulse_tests'/json.loads((BASE/'pulse_test.json').read_text())['id'];meta=json.loads((run/'manifest.json').read_text())
    if meta['status'] not in ('complete','needs_review'):raise ValueError('Run has not finished')
    out=ROOT/'knowledge/Fixed-terrain model/Pulse routing test';out.mkdir(parents=True,exist_ok=True)
    cases=load_cases(run)
    for c in cases:export_csv(c,out)
    plot_curves(cases,out);breakthrough=plot_breakthrough(meta,cases,out);benchmark=connected_benchmark(out);findings=pulse_response(run,cases,out);frames=plot_maps(run,meta,out);checks=zone_checks(cases)
    if not all(c['passed'] for c in checks.values()):raise ValueError('Moat control-volume verification failed')
    review={'status':meta['status'],'run_id':meta['id'],'slurm_job_id':meta['slurm_job_id'],'cases':[c['summary'] for c in cases],
            'frames':frames,'zone_checks':checks,'findings':findings,'tracer_response':breakthrough,'connected_benchmark':benchmark,'timestep_comparison':meta['timestep_comparison'],'timestep_check_passed':meta['timestep_check_passed'],'limits':meta['limits']}
    (out/'review.json').write_text(json.dumps(review,indent=2));pdf_report(meta,cases,checks,out,findings,breakthrough,benchmark)
    # Allow the local dashboard to serve only this report directory's named derivatives.
    (BASE/'pulse_review.json').write_text(json.dumps({'directory':str(out.relative_to(ROOT)),'run_id':meta['id']},indent=2))
    print(json.dumps({'status':review['status'],'output':str(out),'frames':len(frames),'zone_checks':checks},indent=2))


if __name__=='__main__':main()
