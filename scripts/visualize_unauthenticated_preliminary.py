#!/usr/bin/env python3
"""Render depth and a tagged-water pulse through storm and recession."""
import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import BoundaryNorm, LightSource, ListedColormap
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import rasterio
from rasterio.transform import Affine
from scipy.ndimage import binary_erosion, label

INK = '#17352f'
FONT = Path(matplotlib.get_data_path())/'fonts/ttf/DejaVuSans.ttf'
METRICS = (
    ('depth', 'Water remaining at the final hour', 'm', 'Blues', 0.01, 0.70),
    ('recession_wet_hours', 'Time wet after rainfall stopped', 'h', 'PuBu', 0.5, None),
    ('new_ponding_depth', 'Water left where the surface began dry', 'm', 'BuPu', 0.01, 0.35),
    ('pulse_exposure_hours', 'Time weighted by tagged-water fraction', 'h', 'RdPu', 0.005, None),
    ('evaporation', 'Water lost to evaporation', 'mm', 'YlOrBr', 0.10, None),
    ('infiltration', 'Water lost to infiltration and seepage', 'mm', 'GnBu', 0.10, None),
    ('screen', 'Shallow, slow, persistent water', 'h wet after rain', 'OrRd', 6., None),
)


def read_json(path):
    return json.loads(path.read_text())


def mask_edges(values):
    return values & ~binary_erosion(values)


def base_map(domain, spacing):
    z = domain['backdrop']
    hill = LightSource(315, 55).hillshade(z, dx=spacing, dy=spacing)
    shade = .47+.38*hill
    rgb = np.stack((shade*.98, shade, shade*.97), axis=-1)
    rgb[mask_edges(domain['moat'])] = [.13, .47, .55]
    rgb[~np.isfinite(domain['terrain'])] = [.95, .95, .95]
    return rgb


def map_values(base, values, minval, vmax, cmap):
    unit = np.clip(values/vmax, 0, 1)
    colors = matplotlib.colormaps[cmap](.17+.83*unit)[..., :3]
    alpha = np.where(values >= minval, .85, 0.)[..., None]
    return base*(1-alpha) + alpha*colors


def save_gif(cases, base, extent, refs, output):
    """Use matched scales and synchronized snapshots for the three scenarios."""
    size = 365
    labels = ('LOW', 'MEDIUM', 'HIGH')
    history = cases[0]['history']
    alignment = [v['time_s'] for v in history]
    if any([v['time_s'] for v in s['history']] != alignment for s in cases):
        raise ValueError('Scenario frames do not share the same storm clock')
    font = lambda h: ImageFont.truetype(str(FONT), h)
    w = 3*size+4*15
    frames = []
    inv = lambda x, y: ((x-extent[0])/(extent[1]-extent[0])*size,
                        (extent[3]-y)/(extent[3]-extent[2])*size)
    for i, t in enumerate(alignment):
        canvas = Image.new('RGB',(w, size+132),'#f8f8f4')
        painter = ImageDraw.Draw(canvas)
        painter.text((15, 8), 'Angkor moat | Rainfall, ponding and tagged inlet water', fill=INK, font=font(24))
        phase = 'rainfall and inlet flood' if t < 3600 else 'recession'
        painter.text((15, 44), f'{t/3600:g} h since storm start  ·  {phase}', fill=INK, font=font(15))
        for k, s in enumerate(cases):
            ox = 15+k*(size+15)
            with np.load(s['path']/s['history'][i]['depth_file']) as state:
                h = state['depth']
                tag = state['tagged_depth']
            rgb = map_values(base, h, 0.01, .7, 'Blues')
            fraction = np.divide(tag, h, out=np.zeros_like(h), where=h>=.01)
            pulse = np.clip((np.log10(np.maximum(fraction,1e-4))+4)/4,0,1)
            alpha = np.where(tag>=1e-5, .15+.75*pulse, 0)[...,None]
            rgb = rgb*(1-alpha)+np.array([.88,.04,.48])*alpha
            panel = Image.fromarray((255*rgb).astype('uint8')).resize((size,size),Image.Resampling.BILINEAR)
            canvas.paste(panel,(ox,91))
            painter.text((ox, 68),f"{labels[k]}   {s['summary']['scenario']['rain_mm_hr']} mm/h",
                         fill=INK,font=font(16))
            for marker,(x,y) in refs.items():
                xp,yp=inv(x,y)
                px,py=ox+xp,91+yp
                painter.ellipse((px-3,py-3,px+3,py+3),outline='white',fill='#2d211b',width=1)
                tx = px+7 if xp < size-38 else px-27
                ty = py-16 if yp > 20 else py+5
                painter.text((tx,ty),marker,fill='#251b15',stroke_width=2,stroke_fill='white',font=font(10))
            if k==0:
                x_start,y_start=ox+12,91+size-18
                length=200/(extent[1]-extent[0])*size
                painter.line((x_start,y_start,x_start+length,y_start),fill='white',width=5)
                painter.line((x_start,y_start,x_start+length,y_start),fill=INK,width=2)
                painter.text((x_start,y_start-15),'200 m',fill=INK,stroke_width=2,stroke_fill='white',font=font(9))
                painter.text((ox+size-19,97),'N',fill=INK,stroke_width=1,stroke_fill='white',font=font(11))
        painter.text((15, size+98), 'Blue = depth 0.01–0.70 m (darker is deeper). Pink = tagged inlet water.',
                     fill=INK, font=font(14))
        painter.text((15, size+116), 'Frames use variable time steps. Terrain, ground losses and controls are provisional.',
                     fill=INK,font=font(11))
        frames.append(canvas.quantize(colors=192))
    delays = [350 if t < 10800 else 475 for t in alignment]
    delays[-1] = 2200
    frames[0].save(output, save_all=True, append_images=frames[1:], duration=delays,
                   loop=0, disposal=2, optimize=True)


def map_diagnostics(cases, base, extent, refs, output):
    fig, axes=plt.subplots(len(METRICS),len(cases),figsize=(11.5,20.0),layout='constrained')
    for row,(key,title,unit,cmap,vmin,vmax) in enumerate(METRICS):
        arrays = [d['fields'][key] for d in cases]
        if not vmax:
            vmax = max(vmin*1.1, max(float(np.nanmax(v)) for v in arrays))
        for col, (case, field) in enumerate(zip(cases,arrays)):
            ax = axes[row,col]
            ax.imshow(base, extent=extent)
            arr = np.ma.masked_where(~np.isfinite(field) | (field < vmin),field)
            raster=ax.imshow(arr, extent=extent, cmap=cmap, vmin=vmin, vmax=vmax, alpha=.9)
            label_text = title if col==0 else ''
            if row==0:
                label_text=f"{case['summary']['scenario']['id'].title()} · {case['summary']['scenario']['rain_mm_hr']} mm/h\n{label_text}"
            ax.set_title(label_text,loc='left',fontsize=9.0)
            for k,(x,y) in refs.items():
                ax.scatter(x,y,s=7,edgecolor='white',facecolor=INK,linewidth=.4)
                ax.annotate(k,(x,y),xytext=(-8 if k=='SE' else 4,4),
                            textcoords='offset points',fontsize=7,
                            bbox={'facecolor':'white','alpha':.88,'edgecolor':'none','pad':.4})
            ax.set(xticks=[],yticks=[])
        bar=fig.colorbar(raster,ax=axes[row,:],fraction=.032,pad=.015)
        bar.set_label(unit)
    fig.suptitle('Unauthenticated preliminary run | Ponding and water loss across three storms\n'
                 'Blue outline marks the mapped moat. Blank cells fall below the legend minimum.',
                 fontsize=14,color=INK)
    fig.savefig(output,dpi=150)
    plt.close(fig)


def hydrographs(cases, output):
    fig, axes = plt.subplots(3, 1, figsize=(9.0,8.0),sharex=True,layout='constrained')
    peak_moat = 0.0
    final_minimum = 100.0
    for s, color in zip(cases, ['#066a89','#b27d12','#a42154']):
        hist=s['history']
        time=np.array([v['time_s'] for v in hist])/3600
        total=s['summary']['tagged_water_m3']['inlet']
        label_text=s['summary']['scenario']['id'].title()
        axes[0].plot(time,[v['moat_water_m3']/1000 for v in hist], label=label_text, color=color)
        completed_release = np.array([v['tag_released_m3'] >= total * .999999 for v in hist])
        retained = np.array([100*v['tag_m3']/total for v in hist])
        moat = np.array([100*v['moat_tag_m3']/total for v in hist])
        axes[1].plot(time[completed_release],retained[completed_release],label=label_text,color=color)
        axes[2].plot(time,moat,label=label_text,color=color,linestyle='-' if peak_moat < moat.max() else '--')
        peak_moat = max(peak_moat,float(moat.max()))
        final_minimum = min(final_minimum,float(retained[-1]))
    for ax in axes:
        ax.axvspan(0,1,color='#b5e2e7',alpha=.3)
        ax.axvline(1,lw=.8,color='gray',linestyle=':')
        ax.grid(alpha=.2)
    axes[0].legend(ncols=3,fontsize=8)
    axes[0].set_ylabel('Moat storage (thousands of m³)')
    axes[1].set(ylabel='Tag remaining in domain (%)',ylim=(max(0, final_minimum-1),100.3))
    axes[2].set(ylabel='Tag present in moat (%)',xlabel='Hours since storm began',
                ylim=(-.01, max(.05, peak_moat*1.15)))
    fig.suptitle('How much water remains after the rain?',fontsize=15,color=INK)
    fig.savefig(output,dpi=160)
    plt.close(fig)


def setup_map(run, output):
    manifest = read_json(run/'manifest.json')
    cfg = manifest['configuration']
    with np.load(run/'domain.npz') as data:
        base = base_map(data, cfg['spacing_m'])
        previous = data['previous_rain60_depth']
    x0,y0,x1,y1 = manifest['domain']['bounds']
    extent = (x0,x1,y0,y1)
    fig, axes = plt.subplots(1,2,figsize=(11.5,6.35),layout='constrained')
    axes[0].imshow(base,extent=extent)
    axes[1].imshow(base,extent=extent)
    layer = axes[1].imshow(np.ma.masked_where(~np.isfinite(previous) | (previous<.01),previous),
                           extent=extent, cmap='Blues',vmin=.01,vmax=.5,alpha=.8)
    titles = ('Moat, inlet and modeled drainage edges', 'Earlier 60 mm/h run at 10 minutes')
    for ax, title in zip(axes,titles):
        ax.set(title=title, xticks=[], yticks=[])
        for marker,(x,y) in manifest['references_xy'].items():
            ax.scatter(x,y,s=38,facecolor='#ad1655',edgecolor='white',linewidth=1,zorder=3,clip_on=False)
            ax.annotate(marker,(x,y),xytext=(8,11),textcoords='offset points',fontsize=10,
                        bbox={'facecolor':'white','alpha':.88,'edgecolor':'none','pad':1.5})
        middle = (x0+x1)/2
        ax.plot([middle-100,middle+100],[y0+80,y0+80],color='white',lw=5)
        ax.plot([middle-100,middle+100],[y0+80,y0+80],color=INK,lw=2)
        ax.text(middle,y0+110,'200 m',ha='center',color=INK,fontsize=8)
        ax.annotate('N',(x1-100,y1-110),xytext=(x1-100,y1-320),ha='center',fontsize=10,
                    arrowprops={'arrowstyle':'-|>','color':INK},color=INK)
    fig.colorbar(layer,ax=axes[1],fraction=.038,label='Earlier modeled depth (m)')
    fig.suptitle('Unauthenticated preliminary run | Where the water enters and can leave',
                 fontsize=15, color=INK)
    fig.supxlabel('A  inlet supply    ·    B  provisional spill crest    ·    SW and SE  model exits on mapped channels outside the moat',
                  fontsize=10)
    fig.savefig(output,dpi=160)
    plt.close(fig)


def candidate_sites(cases, domain, cfg, transform, output):
    """Rank contiguous shallow/slow areas by agreement across storms, with cell-area checks."""
    support=np.stack([d['fields']['screen']>0 for d in cases]).sum(axis=0).astype('uint8')
    area=cfg['spacing_m']**2
    feature_id,_=label(support>=2)
    sizes=np.bincount(feature_id.ravel())
    groups=np.argsort(sizes[1:])[::-1][:60]+1
    rows=[]
    for group in groups:
        if sizes[group]*area<100:
            continue
        cells=feature_id==group
        rr,cc=np.where(cells)
        mid=((rr-rr.mean())**2+(cc-cc.mean())**2).argmin()
        x,y=transform*(cc[mid]+.5,rr[mid]+.5)
        is_moat=bool(domain['moat'][rr[mid],cc[mid]])
        initially_wet = domain['initial_depth'][cells] >= cfg['wet_depth_m']
        rows.append((round(x,2),round(y,2),round(cells.sum()*area),
                     round(float((support[cells]==3).mean()),3),is_moat,
                     round(float((~initially_wet).mean()),3)))
    with output.open('w',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['UTM48N_easting_m','UTM48N_northing_m','area_m2','fraction_present_all_three',
                         'centre_in_mapped_moat','fraction_initially_dry'])
        writer.writerows(rows)
    return support, len(rows)


def pool_agreement_map(base, consensus, initially_dry, extent, refs, output):
    fig, axes=plt.subplots(1,2,figsize=(11.5,6.0),layout='constrained')
    cmap=ListedColormap(['#f8cb69','#e37e26','#8b2542'])
    bands=BoundaryNorm([.5,1.5,2.5,3.5],cmap.N)
    for ax, title, values in zip(
        axes, ('All persistent shallow pools', 'Persistent pools on initially dry ground'),
        (consensus,np.where(initially_dry,consensus,0)),
    ):
        ax.imshow(base,extent=extent)
        grid=ax.imshow(np.ma.masked_where(values<1,values),extent=extent,cmap=cmap,norm=bands,alpha=.88)
        for marker,(x,y) in refs.items():
            ax.scatter(x,y,s=24,facecolor=INK,edgecolor='white',linewidth=.75,clip_on=False)
            ax.annotate(marker,(x,y),xytext=(5,6),textcoords='offset points',fontsize=8,
                        bbox={'facecolor':'white','alpha':.88,'edgecolor':'none','pad':.6})
        ax.set(title=title,xticks=[],yticks=[])
    colorbar=fig.colorbar(grid,ax=axes[:],fraction=.035,ticks=[1,2,3])
    colorbar.set_label('Number of storms meeting the pooling screen')
    fig.suptitle('Where shallow, slow water persists across the storm cases',fontsize=15,color=INK)
    fig.supxlabel('Pool screen uses depth of 1–30 cm at 24 h and at least 6 h of shallow, slow water.',
                  fontsize=10)
    fig.savefig(output,dpi=160)
    plt.close(fig)


def pulse_route_checks(path, history, domain, transform, reference_b, pulse_volume):
    """Track pulse extent and sampled depth on the candidate crest without inferring flux."""
    dx = transform.a
    _, yc = reference_b
    rows = transform.f - (np.arange(domain['terrain'].shape[0])+.5)*dx
    near_crest = domain['crest']
    first_crest = None
    southmost = None
    peak_crest = 0.0
    peak_tag_south_of_b = 0.0
    for frame in history:
        with np.load(path/frame['depth_file']) as snap:
            depth = snap['depth']
            tag = snap['tagged_depth']
        crest_depth = float(depth[near_crest].max())
        peak_crest = max(peak_crest, crest_depth)
        if first_crest is None and np.max(tag[near_crest]) >= .0001:
            first_crest = frame['time_s']/3600
        detectable = np.nonzero(np.any(tag>=.0001,axis=1))[0]
        if detectable.size:
            sample_y = float(rows[detectable[-1]])
            southmost = sample_y if southmost is None else min(southmost,sample_y)
        peak_tag_south_of_b = max(peak_tag_south_of_b, float(tag[rows<yc-10].sum(dtype='float64')*dx**2))
    return {'first_saved_pulse_on_crest_h':first_crest, 'maximum_sampled_water_depth_on_crest_m':peak_crest,
            'southernmost_detectable_pulse_minus_B_northing_m': None if southmost is None else southmost-yc,
            'maximum_tag_fraction_south_of_B_minus_10m':peak_tag_south_of_b/pulse_volume,
            'pulse_detection_depth_m':.0001}


def visualize(run, output):
    m=read_json(run/'manifest.json')
    cfg=m['configuration']
    d=dict(np.load(run/'domain.npz'))
    output.mkdir(parents=True,exist_ok=True)
    setup_map(run,output/'model_setup.png')
    (x0,y0,x1,y1)=m['domain']['bounds']
    extent=(x0,x1,y0,y1)
    refs=m['references_xy']
    base=base_map(d,cfg['spacing_m'])
    initially_dry = d['initial_depth'] < cfg['wet_depth_m']
    cases=[]
    summaries=[]
    transform=Affine(*m['domain']['transform'])
    for s in cfg['scenarios']:
        path=run/s['id']
        summary=read_json(path/'summary.json')
        fields=dict(np.load(path/'diagnostics.npz'))
        selected=(fields['depth']>=cfg['wet_depth_m']) & (fields['depth']<=cfg['shallow_depth_m'])
        selected &= fields['recession_wet_hours']>=6
        selected &= fields['shallow_slow_hours']>=6
        fields['screen']=np.where(selected,fields['recession_wet_hours'],0)
        fields['new_ponding_depth'] = np.where(initially_dry, fields['depth'], 0)
        fields['evaporation']*=1000
        fields['infiltration']*=1000
        fields['drained_by_final']=((fields['peak_depth']>=cfg['wet_depth_m']) & (fields['depth']<cfg['wet_depth_m'])).astype('float32')
        keys=[key for key,*_ in METRICS]+['peak_depth','pulse_peak_depth','pulse_arrival_hour','drained_by_final','slow_wet_hours']
        with rasterio.open(output/f'{s["id"]}_hydrology.tif','w',driver='GTiff',
                           height=base.shape[0],width=base.shape[1],count=len(keys),dtype='float32',
                           crs='EPSG:32648',transform=transform,compress='deflate',nodata=-9999) as dst:
            for index,key in enumerate(keys,1):
                grid=fields[key]
                valid=np.isfinite(d['terrain']) & (grid>=0)
                dst.write(np.where(valid,grid,-9999).astype('float32'),index)
                dst.set_band_description(index,key)
        hist=read_json(path/'history.json')
        summary['route_checks'] = pulse_route_checks(
            path, hist, d, transform, refs['B'], summary['tagged_water_m3']['inlet'])
        summary['screen_area_m2']=float(np.count_nonzero(selected)*cfg['spacing_m']**2)
        summary['screen_area_outside_moat_m2']=float(np.count_nonzero(selected & ~d['moat'])*cfg['spacing_m']**2)
        summary['screen_area_initially_dry_m2'] = float(
            np.count_nonzero(selected & initially_dry)*cfg['spacing_m']**2)
        summary['final_ponding_on_initially_dry_area_m2'] = float(
            np.count_nonzero(initially_dry & (fields['depth'] >= cfg['wet_depth_m']))*cfg['spacing_m']**2)
        summary['initial_moat_volume_m3']=hist[0]['moat_water_m3']
        summary['total_surface_storage_change_m3']=hist[-1]['water_m3']-hist[0]['water_m3']
        cases.append({'path':path,'summary':summary,'history':hist,'fields':fields})
        summaries.append(summary)
    consensus, nsites = candidate_sites(cases,d,cfg,transform,output/'persistent_pool_candidates.csv')
    with rasterio.open(output/'pooling_agreement.tif','w',driver='GTiff',height=base.shape[0],
                       width=base.shape[1],count=1,dtype='uint8',crs='EPSG:32648',
                       transform=transform,compress='deflate',nodata=255) as dst:
        dst.write(np.where(np.isfinite(d['terrain']),consensus,255).astype('uint8'),1)
        dst.set_band_description(1,'number_of_scenarios_meeting_shallow_slow_persistent_screen')
    # Overview supports visual checks before opening the GIS products.
    pool_agreement_map(base,consensus,initially_dry,extent,refs,output/'persistent_pool_candidates.png')
    map_diagnostics(cases,base,extent,refs,output/'retention_and_water_loss.png')
    hydrographs(cases,output/'storm_response.png')
    save_gif(cases,base,extent,refs,output/'storm_pulse_and_ponding.gif')
    with (output/'scenario_water_budgets.csv').open('w',newline='') as stream:
        names=['initial','rain','inlet','evaporation','infiltration','southwest_outfall',
               'southeast_outfall','final','residual']
        writer=csv.writer(stream)
        writer.writerow(['scenario','rain_mm_hr',*[n+'_m3' for n in names],
                         'final_wet_area_m2','screen_area_m2','tag_remaining_pct','peak_moat_tag_pct'])
        for s in summaries:
            writer.writerow([s['scenario']['id'],s['scenario']['rain_mm_hr'],
                             *[round(s['water_m3'][n],5) for n in names],
                             s['final_wet_area_m2'],s['screen_area_m2'],
                             100*s['water_remaining_fraction'],100*s['peak_moat_tag_fraction']])
    (output/'summary.json').write_text(json.dumps({'scenarios':summaries,'shared_candidate_count':nsites,
                                                  'model_manifest':m},indent=2))
    print(output.resolve(),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--setup-only',action='store_true')
    args=parser.parse_args()
    if args.setup_only:
        args.output.mkdir(parents=True,exist_ok=True)
        setup_map(args.run,args.output/'model_setup.png')
    else:
        visualize(args.run,args.output)


if __name__=='__main__':
    main()
