#!/usr/bin/env python3
"""Delineate a candidate catchment and build provenance-backed historical forcing."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import csv
import hashlib
import json
from pathlib import Path
import sys
from urllib.parse import urlencode
from urllib.request import urlopen

import numpy as np
from pyproj import Transformer
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.warp import reproject

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from hydraulics.monsoon_catchment import catchment_balance, contributing_cells, drainage
from hydraulics.monsoon_forcing import Forcing, Interval, rain_events, utc_time
from scripts.run_monsoon_suite import CONFIG, read, write, digest

UTC=timezone.utc
CAMBODIA=timezone(timedelta(hours=7))
API='https://archive-api.open-meteo.com/v1/archive'
TEMPLE=(13.4125,103.8670)


def delineate(output,basis):
    manifest=read(basis/'manifest.json')
    x,y=manifest['references_xy']['A']
    dx=90.
    xmin,xmax=x-28000,x+38000
    ymin,ymax=y-14000,y+42000
    size=(int(np.ceil((ymax-ymin)/dx)),int(np.ceil((xmax-xmin)/dx)))
    transform=from_origin(xmin,ymax,dx,dx)
    terrain=np.full(size,np.nan,dtype='float32')
    sources=sorted((ROOT/'assets/data/context').glob('Copernicus_DSM_COG_10_N13_00_E10*_DEM.tif'))
    if len(sources)<2:
        raise FileNotFoundError('Both adjacent Copernicus tiles are needed for catchment screening')
    for path in sources:
        with rasterio.open(path) as src:
            reproject(rasterio.band(src,1),terrain,dst_transform=transform,dst_crs='EPSG:32648',
                      dst_nodata=np.nan,resampling=Resampling.average,init_dest_nodata=False)
    _,receiver,order,_=drainage(terrain,dx)
    bx0,by0,bx1,by1=manifest['domain']['bounds']
    gx=xmin+(np.arange(size[1])+.5)*dx
    gy=ymax-(np.arange(size[0])+.5)*dx
    detailed=((gy>=by0)&(gy<by1))[:,None]&((gx>=bx0)&(gx<bx1))[None,:]
    external=np.where(np.isfinite(terrain)&~detailed,dx**2,0.).ravel()
    for i in reversed(order):
        if receiver[i]>=0:
            external[receiver[i]]+=external[i]
    external=external.reshape(size)
    r0,c0=rasterio.transform.rowcol(transform,x,y)
    candidates=[]
    for rr in range(max(0,r0-5),min(size[0],r0+6)):
        for cc in range(max(0,c0-5),min(size[1],c0+6)):
            east,north=transform*(cc+.5,rr+.5)
            distance=np.hypot(east-x,north-y)
            if external[rr,cc]>0 and distance<=450:
                # Require an approach at or above A's northing. The mapped
                # feeder reaches A from the north in the provisional geometry.
                if north>=y-dx/2:
                    candidates.append((float(external[rr,cc])/(1+distance/dx),rr,cc,distance))
    if not candidates:
        raise ValueError('No coarse terrain candidate with an external contribution north of A')
    _,r,c,dist=max(candidates)
    basin=contributing_cells(receiver,order,r*size[1]+c,size)
    if not basin.any() or np.any(basin[[0,-1],:]) or np.any(basin[:,[0,-1]]):
        raise ValueError('Candidate contributing area is empty or reaches the coarse crop edge')
    overlap=basin&detailed
    basin &= ~detailed
    yy,xx=np.where(basin)
    if not xx.size:
        raise ValueError('Coarse contributing basin lies entirely inside the detailed model')
    lonlat=Transformer.from_crs(32648,4326,always_xy=True)
    longitude,latitude=lonlat.transform(xmin+(xx+.5)*dx,ymax-(yy+.5)*dx)
    # Closest ERA5 pixel of each coarse contributing cell. Weights sum to one.
    centres,counts=np.unique(np.column_stack((np.round(latitude*4)/4,np.round(longitude*4)/4)),
                             axis=0,return_counts=True)
    weights=[{'lat':float(lat),'lon':float(lon),'weight':float(n/len(xx))}
             for (lat,lon),n in zip(centres,counts,strict=True)]
    with rasterio.open(output/'candidate_upstream_basin.tif','w',driver='GTiff',height=size[0],
                       width=size[1],crs='EPSG:32648',transform=transform,count=1,dtype='uint8',
                       nodata=255,compress='deflate') as dst:
        dst.write(np.where(np.isfinite(terrain),basin,255).astype('uint8'),1)
        dst.set_band_description(1,'candidate_contributing_area_excludes_detailed_domain')
    result={'status':'estimated coarse topographic contributing area; physical connection unverified',
            'area_m2':float(basin.sum()*dx**2),'outlet_xy':list(transform*(c+.5,r+.5)),
            'snap_distance_m':float(dist),'resolution_m':dx,'detailed_domain_overlap_excluded_m2':float(overlap.sum()*dx**2),
            'routing_basis':'largest distance-weighted external D8 contribution, candidate north of A within 450 m',
            'rain_grid_weights':weights,'source_sha256':{key.name:digest(key) for key in sources}}
    write(output/'catchment.json',result)
    return result


def erasource(year, points, output):
    """Fetch complete hourly precipitation with its prior-hour timestamp semantics."""
    unique=list(dict.fromkeys((round(a,4),round(b,4)) for a,b in points))
    params={'latitude':','.join(str(p[0]) for p in unique),'longitude':','.join(str(p[1]) for p in unique),
            'start_date':f'{year}-04-01','end_date':f'{year}-11-16','hourly':'precipitation',
            'models':'era5','timezone':'GMT','cell_selection':'nearest'}
    url=API+'?'+urlencode(params)
    path=output/f'era5_{year}.json'
    if not path.is_file():
        with urlopen(url,timeout=90) as response:
            data=json.load(response)
        write(path,data)
    result=read(path)
    grids=result if isinstance(result,list) else [result]
    if len(grids)!=len(unique):
        raise ValueError('ERA5 response has a different number of points')
    aligned={}
    for point,grid in zip(unique,grids,strict=True):
        if grid['hourly_units']['precipitation']!='mm':
            raise ValueError('Unexpected precipitation unit')
        timer=grid['hourly']['time']
        series=grid['hourly']['precipitation']
        start=datetime(year,4,1,tzinfo=UTC)
        value={}
        for stamp,p in zip(timer,series,strict=True):
            # Values represent the precipitation accumulated in the previous hour.
            t=datetime.fromisoformat(stamp).replace(tzinfo=UTC)-timedelta(hours=1)
            if t>=start and t<datetime(year,11,16,tzinfo=UTC):
                if p is None or not np.isfinite(p) or p<0:
                    raise ValueError(f'Incomplete ERA5 rainfall at {stamp}')
                value[t]=float(p)
        aligned[point]=value
    all_times=list(aligned[unique[0]])
    expected=(datetime(year,11,16,tzinfo=UTC)-datetime(year,4,1,tzinfo=UTC)).days*24
    if len(all_times)!=expected or any(b-a!=timedelta(hours=1) for a,b in zip(all_times,all_times[1:])):
        raise ValueError('ERA5 hourly timeline is incomplete')
    return all_times,aligned,{'url':url,'sha256':digest(path),
                              'grid_cells':[[g['latitude'],g['longitude']] for g in grids],
                              'source':'ERA5 hourly reanalysis via Open-Meteo; gridded substitute'}


def imported_rain(folder,year):
    """Read gauge/IMERG rainfall already reduced to the two model footprints."""
    path=folder/f'{year}.csv'
    metadata=read(folder/f'{year}.json')
    with path.open(newline='') as stream:
        rows=list(csv.DictReader(stream))
    if len(rows)<2 or not metadata.get('source') or not metadata.get('description'):
        raise ValueError('Rainfall import needs rows and source/description in sidecar JSON')
    t=[utc_time(r['start_utc']) for r in rows]
    minutes=int((t[1]-t[0]).total_seconds()/60)
    if (minutes not in (15,30,60) or t[0]!=datetime(year,4,1,tzinfo=UTC)
        or t[-1]+timedelta(minutes=minutes)!=datetime(year,11,16,tzinfo=UTC)
        or any(b-a!=timedelta(minutes=minutes) for a,b in zip(t,t[1:]))):
        raise ValueError('Rainfall import must cover the continuous April–mid-November UTC window')
    local,upstream=([float(r[k]) for r in rows] for k in ('local_mm','upstream_mm'))
    if not all(np.isfinite(v) and v>=0 for v in [*local,*upstream]):
        raise ValueError('Rainfall import must have finite nonnegative depths in mm')
    return t,local,upstream,minutes,{**metadata,'sha256':digest(path)}


def moat_history(local,inlet,step_h,terrain,initial_stage,cell_area):
    """Provisional seasonal stage from fixed moat hypsometry and storage balance."""
    bed=np.sort(terrain[np.isfinite(terrain)])
    if not bed.size:
        raise ValueError('Missing moat-scoped terrain')
    stages=np.linspace(float(bed[0]),float(bed[-1]+2.0),3001)
    n=np.searchsorted(bed,stages)
    cumulative=np.r_[0.,np.cumsum(bed,dtype=float)]
    volume=cell_area*(n*stages-cumulative[n])
    water=float(np.interp(initial_stage,stages,volume))
    crest=initial_stage+.15
    results=[]
    for rain,a in zip(local,inlet,strict=True):
        surface=float(np.interp(water,volume,stages))
        results.append(surface)
        wetted=cell_area*np.searchsorted(bed,surface)
        additions=rain/1000*bed.size*cell_area+.25*a*step_h*3600
        water+=additions
        loss=(4/24+.1)*step_h/1000*wetted
        spill=1.5*8*max(0.,surface-crest)**1.5*step_h*3600
        water=max(0.,water-loss-spill)
        if water>volume[-1]:
            raise RuntimeError('Seasonal moat stage exceeds hypsometry range')
    return results


def write_csv(path, rows):
    if not rows:
        raise ValueError(f'No rows for {path.name}')
    with path.open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def event_rows(catalogue,period,times,rain,minutes,footprint,year):
    for gap in (3,6,12):
        events=rain_events(rain,minutes,gap)
        additions=[]
        for event in events:
            start=times[event['start_index']]
            if not 5<=start.astimezone(CAMBODIA).month<=10:
                continue
            row={'year':year,'footprint':footprint,'dry_gap_h':gap,'start_utc':start.isoformat(),
                 'end_utc':(times[event['end_index_exclusive']-1]+timedelta(minutes=minutes)).isoformat(),**event}
            additions.append(row)
        catalogue.extend(additions)
        for days in (7,14,30):
            # Calendar-aligned consecutive windows anchored on 1 May local time.
            current=datetime(year,5,1,tzinfo=CAMBODIA)
            stop=datetime(year,11,1,tzinfo=CAMBODIA)
            lengths=[(datetime.fromisoformat(e['start_utc']).astimezone(CAMBODIA),e) for e in additions]
            while current+timedelta(days=days)<=stop:
                end=current+timedelta(days=days)
                active=[e for time,e in lengths if current<=time<end]
                period.append({'year':year,'footprint':footprint,'dry_gap_h':gap,
                               'start_local':current.isoformat(),'window_days':days,'events':len(active),
                               'events_peak_1h_ge_15':sum(x['peak_1h_mm']>=15 for x in active),
                               'events_peak_1h_ge_30':sum(x['peak_1h_mm']>=30 for x in active),
                               'events_peak_1h_ge_60':sum(x['peak_1h_mm']>=60 for x in active)})
                current+=timedelta(days=1)


def window(year,times,local,minutes):
    if year==2020:
        start=datetime(2020,10,4,tzinfo=CAMBODIA).astimezone(UTC)
        return start,start+timedelta(days=14)
    per_day={}
    for t,p in zip(times,local,strict=True):
        d=t.astimezone(CAMBODIA).date()
        if 5<=d.month<=10:
            per_day[d]=per_day.get(d,0.)+p
    candidates=list(per_day)[:-6]
    begin=max(candidates,key=lambda d:sum(per_day[d+timedelta(days=j)] for j in range(7)))
    start=datetime.combine(begin,datetime.min.time(),CAMBODIA).astimezone(UTC)
    return start,start+timedelta(days=7)


def verify(output, package, seasonal, events, counts):
    """Check selected cases against the staged seasonal forcing before publication."""
    grouped={}
    for row in seasonal:
        grouped.setdefault(row['year'],[]).append(row)
    baselines={}
    comparison={}
    for case in package['cases']:
        forcing=Forcing.read(output/case['forcing_file'])
        rows={utc_time(row['start_utc']):row for row in grouped[case['year']]}
        if forcing.duration!=case['event_end_s']+72*3600:
            raise ValueError(f"{case['id']} lacks the 72-hour follow-up")
        rain_before=rain_after=0.
        inlet_peak=0.
        for block in forcing.intervals:
            when=forcing.start_utc+timedelta(seconds=block.start)
            row=rows[when]
            depth=block.rain_mm_h*(block.end-block.start)/3600
            if not np.isclose(depth,row['local_mm'],rtol=0,atol=1.e-10):
                raise ValueError(f"Rainfall changed during staging of {case['id']}")
            if not np.isclose(block.inlet_m3_s,row['estimated_A_m3_s']*case['inlet_scale'],rtol=0,atol=1.e-10):
                raise ValueError(f"Inlet forcing changed during staging of {case['id']}")
            inlet_peak=max(inlet_peak,block.inlet_m3_s)
            if block.start<case['event_end_s']:
                rain_before+=depth
            else:
                rain_after+=depth
        comparison[case['id']]={'window_rain_mm':rain_before,'followup_rain_mm':rain_after,
                                'peak_A_m3_s':inlet_peak}
        if case['variant']=='baseline':
            baselines[case['year']]=forcing
        else:
            baseline=baselines[case['year']]
            if baseline.start_utc!=forcing.start_utc or baseline.ends!=forcing.ends:
                raise ValueError(f"{case['id']} and its baseline use different clocks")
    season_summary={}
    for year,rows in grouped.items():
        wet=[r for r in rows if 5<=utc_time(r['start_utc']).astimezone(CAMBODIA).month<=10]
        season_summary[str(year)]={'local_mm':sum(r['local_mm'] for r in wet),
                                   'upstream_mm':sum(r['upstream_mm'] for r in wet),
                                   'same_grid':len({tuple(g) for g in package['rainfall_sources'][str(year)].get('grid_cells',[])})==1}
    files=['historical_cases.json','rainfall_events.csv','rolling_event_counts.csv',
           'seasonal_water_balance_timeseries.csv','candidate_upstream_basin.tif',
           *(case['forcing_file'] for case in package['cases'])]
    write(output/'verification.json',{'status':'passed','cases':comparison,'seasonal_may_october':season_summary,
                                     'seasonal_intervals':len(seasonal),'event_catalogue_rows':len(events),
                                     'rolling_count_rows':len(counts),
                                     'sha256':{name:digest(output/name) for name in files}})


def build(output,import_folder=None):
    spec=read(CONFIG)
    basis=ROOT/spec['preliminary_basis']
    output.mkdir(parents=True,exist_ok=True)
    catchment=delineate(output,basis)
    with np.load(basis/'domain.npz') as data:
        bed=data['terrain'][data['moat']]
    nominal=read(basis/'manifest.json')['initial_moat_stage_m_provisional']
    rain_cells=[(w['lat'],w['lon']) for w in catchment['rain_grid_weights']]
    years=spec['historical_years']
    if import_folder:
        inputs={year:imported_rain(import_folder,year) for year in years}
    else:
        def retrieve(year):
            times,grids,source=erasource(year,[TEMPLE,*rain_cells],output)
            local=[grids[TEMPLE][t] for t in times]
            upstream=[sum(w['weight']*grids[(w['lat'],w['lon'])][t] for w in catchment['rain_grid_weights']) for t in times]
            return year,(times,local,upstream,60,source)
        with ThreadPoolExecutor(max_workers=3) as pool:
            inputs=dict(pool.map(retrieve,years))
    cases=[]
    sources={}
    event_catalog=[]
    counts=[]
    seasonal=[]
    budgets={}
    for year in years:
        times,local,upstream,minutes,source=inputs[year]
        sources[str(year)]=source
        step_h=minutes/60
        routed,water=catchment_balance(upstream,catchment['area_m2'],step_h)
        local_soil,_=catchment_balance(local,1.,step_h,infiltration_mm_h=1.)
        inlet=[r['inflow_m3_s'] for r in routed]
        level=moat_history(local,inlet,step_h,bed,nominal,4.)
        budgets[str(year)]=water
        event_rows(event_catalog,counts,times,local,minutes,'moat',year)
        event_rows(event_catalog,counts,times,upstream,minutes,'upstream',year)
        for t,p,u,q,soil,z in zip(times,local,upstream,inlet,local_soil,level,strict=True):
            seasonal.append({'year':year,'start_utc':t.isoformat(),'local_mm':p,'upstream_mm':u,
                             'estimated_A_m3_s':q,'local_soil_fraction_end':soil['soil_fraction'],
                             'provisional_moat_stage_start_m':z})
        start,storm_end=window(year,times,local,minutes)
        end=storm_end+timedelta(hours=72)
        indices=[i for i,t in enumerate(times) if start<=t<end]
        if len(indices)!=int((end-start).total_seconds()/(60*minutes)):
            raise ValueError('Historical window lacks continuous rainfall forcing')
        i0=indices[0]
        storm_seconds=(storm_end-start).total_seconds()
        peak=max((i for i in indices if times[i]<storm_end),key=lambda i:inlet[i])
        tag_start=(times[peak]-start).total_seconds()
        variants=[('baseline',1.,None)]
        if year==2020:
            with np.load(basis/'domain.npz') as data:
                z=data['terrain']; width=data['outlet_width']
                tail=(float(np.min(z[width<0]))+.15,float(np.min(z[width>0]))+.15)
            variants += [('half_inlet',.5,None),('double_inlet',2.,None),('elevated_tailwater',1.,tail)]
        for variant,scale,tail in variants:
            ident=f'{year}_{variant}'
            intervals=[]
            for j in indices:
                seconds=(times[j]-start).total_seconds()
                intervals.append(Interval(seconds,seconds+60*minutes,local[j]/step_h,inlet[j]*scale,
                                          tailwater_sw_m=tail[0] if tail else None,
                                          tailwater_se_m=tail[1] if tail else None))
            forcing=Forcing(start.isoformat(),intervals)
            file=f'{ident}.csv'
            forcing.write(output/file)
            cases.append({'id':ident,'year':year,'variant':variant,'forcing_file':file,
                          'event_end_s':storm_seconds,'inlet_tag_start_s':tag_start,
                          'inlet_tag_end_s':tag_start+1800,'initial_soil_fraction':local_soil[i0-1]['soil_fraction'],
                          'initial_moat_stage_m':level[i0],'rain_source':source['source'],
                          'inlet_scale':scale,'tailwater_reference_m':tail,
                          'subhourly_peak_30min_resolved':minutes<=30,
                          'start_local':start.astimezone(CAMBODIA).isoformat(),
                          'event_end_local':storm_end.astimezone(CAMBODIA).isoformat(),
                          'end_local':end.astimezone(CAMBODIA).isoformat()})
    write_csv(output/'rainfall_events.csv',event_catalog)
    write_csv(output/'rolling_event_counts.csv',counts)
    write_csv(output/'seasonal_water_balance_timeseries.csv',seasonal)
    package={'cases':cases,'rainfall_sources':sources,'catchment':catchment,'catchment_water_budgets':budgets,
        'assumptions':{'moat_capture_fraction_of_A_for_seasonal_stage':.25,'fixed_provisional_moat_spill_above_baseline_m':.15,
                       'tailwater_sensitivity_above_each_downstream_low_cell_m':.15,
                       'background_moat_stage_is_estimated':True,
                       'hourly_rainfall_forcing_does_not_resolve_30_minute_peaks':True}}
    write(output/'historical_cases.json',package)
    verify(output,package,seasonal,event_catalog,counts)
    print(output.resolve(),flush=True)


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    parser.add_argument('--rain-import',type=Path,help='Optional contiguous local/upstream year CSVs with source JSON sidecars')
    args=parser.parse_args()
    build(args.output,args.rain_import)


if __name__=='__main__':
    main()
