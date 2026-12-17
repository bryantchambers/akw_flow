#!/usr/bin/env python3
"""Verify a completed monsoon suite and publish its comparison figures, GIS and budgets."""
from argparse import ArgumentParser
from bisect import bisect_right
from pathlib import Path
import csv
import hashlib
import json
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import LightSource
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import rasterio
from rasterio.transform import Affine

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.run_monsoon_suite import read, write
from hydraulics.monsoon_forcing import Forcing
from scripts.visualize_unauthenticated_preliminary import map_values

COLORS=['#0f6270','#9c3357','#547a31','#9f6616','#305789','#714198']


def prescribed_volume(forcing, start, end):
    volume=0.
    for block in forcing.intervals:
        a,b=max(start,block.start),min(end,block.end)
        if a<b:
            volume+=(b-a)*block.inflow((a+b)/2)
    return volume


def verified_cases(run, manifest):
    cases=[]
    for name in manifest['case_order']:
        path=run/name
        summary=read(path/'summary.json')
        history=read(path/'history.json')
        forcing=Forcing.read(run/'forcing'/f'{name}.csv')
        assert summary['status']=='complete' and history[-1]['time_s']==forcing.duration
        assert history[0]['time_s']==0 and all(a['time_s']<b['time_s'] for a,b in zip(history,history[1:]))
        w=summary['water_m3']; soil=summary['soil_m3']
        assert np.isclose(w['rain'],forcing.rain_total_mm/1000*manifest['domain']['valid_area_m2'],rtol=1e-8,atol=1e-8)
        assert np.isclose(w['inlet'],prescribed_volume(forcing,0,forcing.duration),rtol=1e-8,atol=1e-8)
        tag_start=summary['case'].get('inlet_tag_start_s',0)
        tag_end=summary['case'].get('inlet_tag_end_s',0)
        assert np.isclose(summary['tagged_m3']['inlet_tag']['release'],
                          prescribed_volume(forcing,tag_start,tag_end),rtol=1e-8,atol=1e-8)
        balances=[(w,w['initial']+w['rain']+w['inlet']),(soil,soil['initial']+soil['transfer_in'])]
        balances.extend((tag,tag['release']) for tag in summary['tagged_m3'].values())
        for budget,volume in balances:
            assert abs(budget['residual'])<=max(1e-7,1e-6*volume),(name,budget)
        with np.load(path/'diagnostics.npz') as data:
            fields={key:data[key] for key in ('h','peak_depth','evaporation','infiltration','seepage','recession_wet_hours',
                                             'shallow_slow_hours','tag_a','tag_m','moat_tag_exposure_h','inlet_tag_exposure_h')}
        for k,value in fields.items():
            assert np.isfinite(value).all() and (value>=0).all(),(name,k)
        for tag in ('tag_a','tag_m'):
            assert float((fields[tag]-fields['h']).max())<=1e-6
        with np.load(path/'initial.npz') as initial:
            dry=initial['depth']<.01
        fields['new_pool_depth']=np.where(dry,fields['h'],0)
        fields['ground_transfer']=fields['infiltration']+fields['seepage']
        cases.append(dict(path=path,name=name,summary=summary,history=history,fields=fields))
    return cases


def label(case):
    s=case['summary']['case']
    if 'rain_hours' in s:
        return f"{s['rain_hours']} h rain · {s['initial_soil_fraction']:.0%} soil"
    return f"{s['year']} · {s['variant'].replace('_',' ')}"


def interval_outfalls(history):
    """Derive mean flow over each pair of saved cumulative volume records."""
    for previous,current in zip(history,history[1:]):
        dt=current['time_s']-previous['time_s']
        yield tuple((current[key]-previous[key])/dt for key in ('southwest_outfall','southeast_outfall'))


def plot_timeseries(cases,path):
    fig,axes=plt.subplots(6,1,figsize=(10,13),sharex=True,layout='constrained')
    for s,col in zip(cases,COLORS,strict=False):
        hist=s['history']
        t=np.array([p['time_s'] for p in hist])/3600
        since=t-s['summary']['case']['event_end_s']/3600
        tag_a=s['summary']['tagged_m3']['inlet_tag']['release']
        tag_m=s['summary']['tagged_m3']['moat_tag']['release']
        def plot(ax,key,scale=1,**kwargs):
            v=np.array([row[key] if row[key] is not None else np.nan for row in hist])
            ax.plot(since,v*scale,color=col,**kwargs)
        plot(axes[0],'rain_mm_h',label=label(s),drawstyle='steps-post')
        plot(axes[1],'inlet_rate_m3_s',drawstyle='steps-post')
        plot(axes[2],'moat_stage_m')
        sw,se=np.array(list(interval_outfalls(hist))).T
        axes[3].stairs(sw,since,color=col)
        axes[3].stairs(se,since,color=col,linestyle='--')
        plot(axes[4],'new_wet_m2',1e-6)
        if tag_m>0:
            tt=since>=0
            axes[5].plot(since[tt],[100*row['moat_tag_m3']/tag_m for row,ok in zip(hist,tt,strict=True) if ok],color=col)
        if tag_a>0:
            plot(axes[5],'inlet_tag_in_moat_m3',100./tag_a,linestyle=':')
    for ax,y in zip(axes,('Rain (mm/h)','Estimated inlet at A (m³/s)','Moat stage (m, provisional datum)',
                           'Outfall flow (m³/s)\nSW solid, SE dashed','Newly wet ground (km²)',
                           'Tagged water (%)\nMoat release solid, A arrival dotted'),strict=True):
        ax.set_ylabel(y)
        ax.axvline(0,color='#748177',linestyle=':',lw=.8)
        ax.grid(alpha=.22)
    axes[0].legend(ncol=2,fontsize=9)
    axes[-1].set_xlabel('Hours relative to end of the storm or wet window')
    fig.suptitle('Angkor Wat monsoon scenarios | Matched storm and recession diagnostics',fontsize=15)
    fig.savefig(path,dpi=130)
    plt.close(fig)


def maps(cases,back,extent,path):
    views=[
        ('peak_depth','Peak depth (m)','Blues',.01,.60,1.),
        ('new_pool_depth','New ponding at end (m)','BuPu',.01,.35,1.),
        ('recession_wet_hours','Recession wet time (h)','GnBu',.5,72.,1.),
        ('evaporation','Surface evaporation (mm)','YlOrBr',.10,None,1000.),
        ('ground_transfer','Infiltration and seepage (mm)','PuBuGn',.10,None,1000.),
        ('moat_tag_exposure_h','Exposure to storm-end moat tag (h)','RdPu',.01,None,1.),
    ]
    n=len(cases)
    fig,axes=plt.subplots(len(views),n,figsize=(max(9,3.3*n),18),layout='constrained',squeeze=False)
    for i,(key,title,cmap,minimum,maximum,multiplier) in enumerate(views):
        maxval=maximum or max(minimum+1e-3,max(float(s['fields'][key].max())*multiplier for s in cases))
        for j,s in enumerate(cases):
            ax=axes[i,j]
            v=s['fields'][key]*multiplier
            ax.imshow(back,extent=extent)
            layer=ax.imshow(np.ma.masked_less(v,minimum),extent=extent,cmap=cmap,vmin=minimum,vmax=maxval,alpha=.88)
            ax.set(xticks=[],yticks=[])
            if i==0:
                ax.set_title(label(s),fontsize=8)
        bar=fig.colorbar(layer,ax=axes[i,:],fraction=.025,pad=.02)
        bar.set_label(title,fontsize=9)
    fig.suptitle('Angkor Wat | Ponding, tagged water and water losses',fontsize=16)
    fig.savefig(path,dpi=115)
    plt.close(fig)


def animate(cases,back,path):
    timing=[np.array([row['time_s']-s['summary']['case']['event_end_s'] for row in s['history']]) for s in cases]
    start=min(float(t[0]) for t in timing)
    end=max(float(t[-1]) for t in timing)
    times=sorted(set(np.linspace(start,end,30).tolist()+[0.,86400.,259200.]))
    times=[t for t in times if start<=t<=end]
    axes_count=2
    size=298
    font_path=Path(matplotlib.get_data_path())/'fonts/ttf/DejaVuSans.ttf'
    font=lambda n:ImageFont.truetype(str(font_path),n)
    back=back[::2,::2]
    frames=[]
    cache={}
    for t in times:
        frame=Image.new('RGB',(axes_count*(size+20)+12,((len(cases)+1)//2)*(size+39)+62),'#f8f8f4')
        painter=ImageDraw.Draw(frame)
        ink='#17352f'
        delta=f'{t/3600:+.1f} h' if end-start>=3600 else f'{t:+.2f} s'
        painter.text((12,8),f'{delta} relative to the end of the storm or wet window',fill=ink,font=font(18))
        for i,s in enumerate(cases):
            col,row=i%axes_count,i//axes_count
            x,y=12+col*(size+20),38+row*(size+39)
            ti=timing[i]
            if t<ti[0]:
                painter.text((x,y),label(s),fill=ink,font=font(12))
                painter.rectangle((x,y+20,x+size,y+20+size),fill='#e8ebe4')
                painter.text((x+15,y+35),'Window has yet to start',fill=ink,font=font(13))
                continue
            index=max(0,min(len(ti)-1,bisect_right(ti,t)-1))
            previous=cache.get(i)
            if previous is None or previous[0]!=index:
                with np.load(s['path']/s['history'][index]['file']) as data:
                    depth=data['depth']
                    tag_a=data['inlet_tag']
                    tag_m=data['moat_tag']
                image=map_values(back,depth,.01,.65,'Blues')
                for tag,color in ((tag_m,[.0,.62,.47]),(tag_a,[.87,.05,.47])):
                    share=np.divide(tag,depth,out=np.zeros_like(tag),where=depth>=.01)
                    alpha=np.where(tag>=1e-5,np.clip(.18+.65*np.sqrt(share),0.,.9),0.)[...,None]
                    image=image*(1-alpha)+np.array(color)*alpha
                raster=Image.fromarray((255*image).astype(np.uint8)).resize((size,size),Image.Resampling.BILINEAR)
                cache[i]=(index,raster)
            frame.paste(cache[i][1],(x,y+20))
            painter.text((x,y),f'{label(s)}  ({ti[index]/3600:+.0f} h)',fill=ink,font=font(12))
        painter.text((12,frame.height-22),'Blue: depth   ·   Green: storm-end moat water   ·   Pink: inlet pulse',
                     fill=ink,font=font(11))
        frames.append(frame.quantize(colors=160))
    frames[0].save(path,save_all=True,append_images=frames[1:],duration=[420]*(len(frames)-1)+[1800],
                   loop=0,disposal=2,optimize=True)
    return len(frames)


def publish(run,out):
    manifest=read(run/'manifest.json')
    cases=verified_cases(run,manifest)
    out.mkdir(parents=True,exist_ok=True)
    with np.load(run/'domain.npz') as data:
        terrain=data['terrain']
        backdrop=data['backdrop']
    dx=manifest['domain']['spacing_m']
    shade=LightSource(315,55).hillshade(backdrop,dx=dx,dy=dx)
    back=np.repeat((.48+.38*shade)[...,None],3,axis=2)
    lo,bot,hi,top=manifest['domain']['bounds']
    extent=(lo,hi,bot,top)
    figure_cases=cases if manifest['kind']=='controlled' else [s for s in cases if s['summary']['case'].get('variant')=='baseline']
    plot_timeseries(cases,out/'storm_response.png')
    maps(figure_cases,back,extent,out/'ponding_and_losses.png')
    frames=animate(figure_cases,back,out/'storm_animation.gif')
    columns=('case','rain_mm','initial_soil_fraction','inlet_m3','evaporation_m3','infiltration_m3','seepage_m3',
             'southwest_outfall_m3','southeast_outfall_m3','final_m3','final_wet_area_m2','new_wet_area_24h_m2',
             'new_wet_area_72h_m2','moat_tag_remaining_percent','crest_south_m3')
    files=[]
    with (out/'comparison.csv').open('w',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(columns)
        for s in cases:
            name=s['name']
            v=s['summary']; w=v['water_m3']; tm=v['tagged_m3']['moat_tag']
            events=v['recession_snapshots']
            writer.writerow([name,v['case']['rainfall_mm'],v['case']['initial_soil_fraction'],
                             *[w[key] for key in ('inlet','evaporation','infiltration','seepage','southwest_outfall','southeast_outfall','final')],
                             v['final_wet_area_m2'],events.get('24',{}).get('new_wet_m2'),events.get('72',{}).get('new_wet_m2'),
                             100*tm['final']/tm['release'] if tm['release'] else None,v['crest_south_m3']])
            grid=out/f'{name}_hydrology.tif'
            with rasterio.open(grid,'w',driver='GTiff',width=terrain.shape[1],height=terrain.shape[0],
                               count=len(s['fields']),dtype='float32',crs=manifest['domain']['crs'],
                               transform=Affine(*manifest['domain']['transform']),compress='deflate',nodata=-9999) as dst:
                for i,(key,values) in enumerate(s['fields'].items(),1):
                    dst.write(np.where(np.isfinite(terrain),values,-9999).astype('float32'),i)
                    dst.set_band_description(i,key)
            files.append(grid.name)
            hydrograph=out/f'{name}_hydrograph.csv'
            with hydrograph.open('w',newline='') as flow_stream:
                flow_writer=csv.writer(flow_stream)
                flow_writer.writerow(('start_s','end_s','rain_mm_h_at_start','inflow_A_m3_s_at_start',
                                      'outflow_SW_mean_m3_s','outflow_SE_mean_m3_s','moat_stage_m_at_end',
                                      'moat_storage_m3_at_end','new_wet_m2_at_end',
                                      'moat_tag_m3_at_end','inlet_tag_in_moat_m3_at_end'))
                hist=s['history']
                for a,b,(sw,se) in zip(hist[:-1],hist[1:],interval_outfalls(hist),strict=True):
                    flow_writer.writerow((a['time_s'],b['time_s'],a['rain_mm_h'],a['inlet_rate_m3_s'],sw,se,
                                          b['moat_stage_m'],b['moat_storage_m3'],b['new_wet_m2'],
                                          b['moat_tag_m3'],b['inlet_tag_in_moat_m3']))
            files.append(hydrograph.name)
    files.extend(['comparison.csv','storm_response.png','ponding_and_losses.png','storm_animation.gif','summary.json'])
    for s in cases:
        target=out/f'{s["name"]}_forcing.csv'
        target.write_bytes((run/'forcing'/f'{s["name"]}.csv').read_bytes())
        files.append(target.name)
    write(out/'summary.json',{'id':manifest['id'],'kind':manifest['kind'],'status':'complete',
                               'cases':[s['summary'] for s in cases],'available_files':files,
                               'domain':manifest['domain'],'animation_frames':frames})
    hashes={}
    for name in files:
        with (out/name).open('rb') as stream:
            hashes[name]=hashlib.file_digest(stream,'sha256').hexdigest()
    with Image.open(out/'storm_animation.gif') as check:
        assert check.n_frames==frames
    write(out/'verification.json',{'status':'passed','cases':len(cases),'frames':frames,'sha256':hashes})
    print(out.resolve(),flush=True)


if __name__=='__main__':
    parser=ArgumentParser(description=__doc__)
    parser.add_argument('run',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    publish(args.run,args.output)
