#!/usr/bin/env python3
"""Build complete, email-sized site-expert PDFs and round-trip response workbooks.

Existing survey geometry and saved hydraulics only. No model execution or edits.
Phases: prepare -> fetch (network) -> render -> assemble -> verify.
"""
import os
os.environ.setdefault('MPLCONFIGDIR', str(__import__('pathlib').Path(__file__).resolve().parents[1] / '.runtime/site-review/matplotlib'))
os.environ['OPENBLAS_NUM_THREADS'] = '1'
os.environ['OMP_NUM_THREADS'] = '1'
import argparse
import csv
import hashlib
import io
import json
import math
import sys
import time
import urllib.request
import zipfile
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

# SQLite random reads against PROJ on NFS are extremely slow. Cache only the
# small reference database on local scratch; the durable qmodel environment is
# unchanged. This temporary directory is removed when the report process exits.
_proj_scratch = tempfile.TemporaryDirectory(prefix='qmodel-report-proj-')
_proj_source = Path(sys.prefix) / 'lib/python3.12/site-packages/pyproj/proj_dir/share/proj'
if (_proj_source / 'proj.db').is_file():
    shutil.copy2(_proj_source / 'proj.db', Path(_proj_scratch.name) / 'proj.db')
    if (_proj_source / 'proj.ini').is_file():
        shutil.copy2(_proj_source / 'proj.ini', Path(_proj_scratch.name) / 'proj.ini')
    os.environ['PROJ_DATA'] = _proj_scratch.name
os.environ['PROJ_NETWORK'] = 'OFF'

import numpy as np
import rasterio
from rasterio.windows import from_bounds
from pyproj import Transformer, datadir
if (_proj_source / 'proj.db').is_file(): datadir.set_data_dir(_proj_scratch.name)
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import map_coordinates
from shapely.geometry import shape, box, Point
from shapely.ops import transform as geom_transform
from shapely import STRtree
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import LightSource
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hydraulics import physical_review as review
from hydraulics.site_review_exchange import PACKETS, build_workbook, item_token, questions
from hydraulics.water_case import case_directory
from hydraulics import water_network_view as network

TO_XY = Transformer.from_crs(4326, 32648, always_xy=True)
TO_GEO = Transformer.from_crs(32648, 4326, always_xy=True)
TO_MERC = Transformer.from_crs(32648, 3857, always_xy=True)
EARTH = 20037508.342789244
ZOOM = 18
SERVICE = 'https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer'
CACHE = ROOT / 'assets/private/physical_boundary_review/imagery_cache'
PAGE = landscape(A4)
INK = '#203b35'
PAPER = '#ffffff'
WORK = None
_PDF_SCRATCH = None
_PDF_IMAGES = {}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')


def prepare(case, output=None):
    directory = case_directory(case); model, folder = network.scope(case)
    context = review.case_context(case, 'final')
    with rasterio.open(directory / 'terrain.tif') as src:
        bounds = src.bounds
        corners = [TO_GEO.transform(x, y) for x in (bounds.left, bounds.right) for y in (bounds.bottom, bounds.top)]
    geographic = [min(p[0] for p in corners), min(p[1] for p in corners), max(p[0] for p in corners), max(p[1] for p in corners)]
    ports, truncated = review.port_candidates(geographic, case, limit=20000)
    if truncated: raise ValueError('Contact inventory exceeds export limit; do not issue an incomplete packet')
    state = review.state(); items = {c['id']: c for c in [*review.seed_candidates(), *ports]}
    for key, record in state['records'].items(): items[key] = {**items.get(key, {}), **record}
    items = review.ranked(list(items.values()), state['records'])
    for i, candidate in enumerate(items, 1): candidate['review_id'] = f'R{i:05d}'
    packet_id = datetime.now(timezone.utc).strftime('site_review_%Y%m%dT%H%M%S')
    output = output or ROOT / 'knowledge/Fixed-terrain model/Site expert review' / packet_id
    output.mkdir(parents=True, exist_ok=False)
    manifest = {'schema_version': 1, 'packet_id': packet_id, 'created_utc': review.utc(),
        'output_directory': str(output), 'context': context, 'ledger_revision': state['revision'],
        'seed_sha256': review.file_identity(review.SEEDS, True)['sha256'],
        'port_sha256': review.file_identity(folder / 'ports.geojson', True)['sha256'],
        'network_directory': str(folder), 'model_directory': str(directory), 'bounds_xy': list(bounds),
        'items': items, 'coverage': 'All existing mapped native channel/storage contacts plus curated and saved review items; not an exhaustive crossing, inlet or outlet survey.',
        'limits': ['Current terrain is not verified submerged bathymetry; elevation datum/accuracy/acquisition date are unconfirmed.',
                   'Saved flow is a hypothetical 60-second relaxation, not observations, steady flow or a residence-time result.',
                   'Satellite retrieval date differs from acquisition date; imagery date is not provided by the tiles.',
                   'Expert responses are independent annotations; no automatic geometry or forcing changes.']}
    manifest['source_digest'] = review.digest({'context': context, 'seed': manifest['seed_sha256'],
        'ports': manifest['port_sha256'], 'items': [item_token(c) for c in items]})
    write(output / 'manifest.json', manifest)
    print(json.dumps({'prepared': str(output), 'packet_id': packet_id, 'items': len(items)}), flush=True)
    return output


def satellite_bounds(candidate):
    x, y = TO_XY.transform(*candidate['geometry']['coordinates'])
    # 240 x 160 m field view: enough context without burying a small crossing.
    return x - 120, y - 80, x + 120, y + 80


def tile_range(bounds):
    a, b = TO_MERC.transform(bounds[0], bounds[1]); c, d = TO_MERC.transform(bounds[2], bounds[3])
    span = 2 * EARTH / 2**ZOOM
    x0, x1 = math.floor((a + EARTH) / span), math.floor((c + EARTH) / span)
    y0, y1 = math.floor((EARTH - d) / span), math.floor((EARTH - b) / span)
    return x0, y0, x1, y1


def cache_satellite_tile(tile):
    x, y = tile; path = CACHE / f'{ZOOM}_{x}_{y}.jpg'
    if not path.exists():
        url = f'{SERVICE}/tile/{ZOOM}/{y}/{x}'
        for attempt in range(3):
            try:
                with urllib.request.urlopen(url, timeout=25) as response: data = response.read()
                with Image.open(io.BytesIO(data)) as im:
                    if im.size != (256, 256): raise ValueError('Invalid tile dimensions')
                    rgb=np.asarray(im.convert('RGB')).astype(float)
                    if np.mean(rgb.max(axis=2)-rgb.min(axis=2))<1.5:
                        raise ValueError('Unavailable/grey satellite imagery tile; not a usable photograph')
                path.write_bytes(data); break
            except Exception:
                if attempt == 2: raise
                time.sleep(attempt + 1)
    data = path.read_bytes()
    return {'x': x, 'y': y, 'zoom': ZOOM, 'file': path.name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def fetch_imagery(manifest, limit=None):
    CACHE.mkdir(parents=True, exist_ok=True)
    needed = set()
    for c in (manifest['items'][:limit] if limit else manifest['items']):
        if not c.get('geometry'): continue
        x0, y0, x1, y1 = tile_range(satellite_bounds(c))
        needed.update((x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1))
    metadata_file = CACHE / 'service.json'
    if not metadata_file.exists():
        with urllib.request.urlopen(SERVICE + '?f=json', timeout=30) as response: metadata_file.write_bytes(response.read())
    records = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for i, value in enumerate(pool.map(cache_satellite_tile, sorted(needed)), 1):
            records.append(value)
            if i % 200 == 0: print(f'Imagery {i}/{len(needed)} tiles', flush=True)
    output = Path(manifest['output_directory'])
    write(output / ('imagery_provenance_sample.json' if limit else 'imagery_provenance.json'), {'service_url': SERVICE, 'retrieved_utc': review.utc(),
        'copyright': json.loads(metadata_file.read_text()).get('copyrightText'),
        'photo_acquisition_date': 'Not supplied in tile response; unverified', 'tiles': records})
    print(f'Imagery ready: {len(records)} verified tiles', flush=True)


def load_worker(manifest_path, raster_cache=None):
    global WORK
    manifest = json.loads(Path(manifest_path).read_text()); folder = Path(manifest['network_directory'])
    layers = {}
    for name in ('reaches', 'waterbodies'):
        data = json.loads((folder / f'{name}.geojson').read_text())['features']
        geoms = [geom_transform(TO_XY.transform, shape(f['geometry'])) for f in data]
        layers[name] = (geoms, [f['properties'] for f in data], STRtree(geoms))
    model = Path(raster_cache) if raster_cache else Path(manifest['model_directory'])
    WORK = {'manifest': manifest, 'layers': layers, 'terrain': rasterio.open(model / 'terrain.tif'),
            'final': rasterio.open(model / 'final.tif') if (model/'final.tif').exists() else None, 'output': Path(manifest['output_directory']),
            'locator_base': Image.open(Path(manifest['output_directory'])/'locator_base.jpg').convert('RGB')}


def read_window(src, bounds, bands=1, pixels=None):
    window = from_bounds(*bounds, src.transform)
    kwargs = {'window': window, 'boundless': True, 'masked': True}
    if pixels: kwargs['out_shape'] = (pixels[1], pixels[0]) if isinstance(bands, int) else (len(bands), pixels[1], pixels[0])
    a = src.read(bands, **kwargs)
    return np.ma.filled(a.astype(float), np.nan)


def axes(bounds, figsize=(5.0, 4.1)):
    fig, ax = plt.subplots(figsize=figsize, dpi=160); fig.patch.set_facecolor('white')
    fig.subplots_adjust(left=.035, right=.985, bottom=.08, top=.97)
    ax.set_xlim(bounds[0], bounds[2]); ax.set_ylim(bounds[1], bounds[3]); ax.set_aspect('equal')
    ax.set_xticks([]); ax.set_yticks([]); ax.set_facecolor('#eeeeee')
    width = bounds[2] - bounds[0]; height = bounds[3] - bounds[1]
    length = 20 if width <= 250 else 100
    x, y = bounds[0] + width * .06, bounds[1] + height * .07
    ax.plot([x, x + length], [y, y], color='white', linewidth=6, zorder=30)
    ax.plot([x, x + length], [y, y], color='black', linewidth=2, zorder=31)
    ax.text(x + length / 2, y + height * .025, f'{length} m', ha='center', fontsize=9, color='black',
            bbox={'facecolor': 'white', 'edgecolor': 'none', 'alpha': .9, 'pad': 1}, zorder=32)
    ax.annotate('N', xy=(bounds[2]-width*.06,bounds[3]-height*.08),
        xytext=(bounds[2]-width*.06,bounds[3]-height*.23), ha='center', fontsize=10,
        color='black', bbox={'facecolor':'white','alpha':.9,'edgecolor':'none'},
        arrowprops={'arrowstyle':'-|>','color':'black','lw':1.4}, zorder=32)
    return fig, ax


def marker(ax, x, y):
    ax.scatter([x], [y], s=115, facecolors='none', edgecolors='white', linewidths=4, zorder=39)
    ax.scatter([x], [y], s=115, facecolors='none', edgecolors='#d50042', linewidths=2, zorder=40)
    ax.plot([x-3, x+3], [y, y], color='#d50042', linewidth=1.5, zorder=41)
    ax.plot([x, x], [y-3, y+3], color='#d50042', linewidth=1.5, zorder=41)


def save_fig(fig, path):
    buffer = io.BytesIO(); fig.savefig(buffer, format='png', dpi=160, bbox_inches='tight', pad_inches=.08); plt.close(fig)
    with Image.open(buffer) as image: image.convert('RGB').save(path, 'JPEG', quality=89, subsampling=0, optimize=True)


def draw_geometries(ax, bounds, selected=None):
    for name, colour in [('waterbodies', '#2865a8'), ('reaches', '#007f82')]:
        geoms, props, tree = WORK['layers'][name]
        for index in tree.query(box(*bounds), predicate='intersects'):
            geom = geoms[index].intersection(box(*bounds)); prop = props[index]
            is_selected = selected and (prop.get('id') == selected.get('reach_id') or prop.get('id') == selected.get('storage_id'))
            def line(g):
                if g.geom_type == 'Polygon':
                    xy = np.asarray(g.exterior.coords); ax.fill(xy[:,0], xy[:,1], color=colour, alpha=.08, zorder=3)
                    ax.plot(xy[:,0], xy[:,1], color=colour, linewidth=1.6 if is_selected else .8, zorder=4)
                elif g.geom_type in ('LineString','LinearRing'):
                    xy = np.asarray(g.coords); ax.plot(xy[:,0],xy[:,1],color=colour,linewidth=2 if is_selected else 1,zorder=5)
                else:
                    for part in getattr(g, 'geoms', []): line(part)
            line(geom)


def satellite_image(bounds, width, height):
    x0,y0,x1,y1=tile_range(bounds)
    mosaic = Image.new('RGB',((x1-x0+1)*256,(y1-y0+1)*256))
    for tx in range(x0,x1+1):
        for ty in range(y0,y1+1):
            tile=CACHE/f'{ZOOM}_{tx}_{ty}.jpg'
            if not tile.exists(): raise FileNotFoundError(f'Missing satellite tile: {tile.name}')
            with Image.open(tile) as im: mosaic.paste(im.convert('RGB'),((tx-x0)*256,(ty-y0)*256))
    rgb=np.asarray(mosaic); w,h=width,height
    xx=np.linspace(bounds[0],bounds[2],w); yy=np.linspace(bounds[3],bounds[1],h)
    mx,my=TO_MERC.transform(*np.meshgrid(xx,yy)); span=2*EARTH/2**ZOOM
    px=(mx+EARTH)/span*256-x0*256-.5; py=(EARTH-my)/span*256-y0*256-.5
    return np.stack([map_coordinates(rgb[:,:,band],[py,px],order=1,mode='nearest') for band in range(3)],axis=2)


def satellite(candidate, path):
    bounds = satellite_bounds(candidate)
    fig,ax=axes(bounds,(7.2,4.8)); ax.imshow(satellite_image(bounds, 1000, 667),extent=(bounds[0],bounds[2],bounds[1],bounds[3]),origin='upper')
    x,y=TO_XY.transform(*candidate['geometry']['coordinates']);marker(ax,x,y)
    # Pale crosshair only: preserve the photograph instead of hiding features with model layers.
    save_fig(fig,path)


def render_item(candidate):
    output=WORK['output']/'images'/candidate['review_id'];output.mkdir(parents=True,exist_ok=True)
    if not candidate.get('geometry'): return {'id':candidate['review_id'],'non_spatial':True}
    x,y=TO_XY.transform(*candidate['geometry']['coordinates']);local=(x-110,y-110,x+110,y+110)
    locator=WORK['locator_base'].copy();draw=ImageDraw.Draw(locator);b=WORK['manifest']['bounds_xy']
    lx=(x-b[0])/(b[2]-b[0])*locator.width;ly=(b[3]-y)/(b[3]-b[1])*locator.height
    draw.ellipse((lx-12,ly-12,lx+12,ly+12),outline='white',width=7)
    draw.ellipse((lx-12,ly-12,lx+12,ly+12),outline='#d50042',width=4)
    locator.save(output/'locator.jpg','JPEG',quality=90)
    attrs=candidate.get('mapped_attributes',{}); context=(x-350,y-350,x+350,y+350)
    if not (output/f'satellite_z{ZOOM}.jpg').exists(): satellite(candidate,output/f'satellite_z{ZOOM}.jpg')
    z=read_window(WORK['terrain'],local); h,qx,qy=read_window(WORK['final'],local,(1,2,3))
    valid=np.isfinite(z); fill=np.where(valid,z,np.nanmedian(z) if valid.any() else 0)
    shade=LightSource(azdeg=315,altdeg=45).hillshade(fill,vert_exag=1,dx=.5,dy=.5)
    fig,ax=axes(local);ax.imshow(np.where(valid,shade,np.nan),extent=(local[0],local[2],local[1],local[3]),origin='upper',cmap='gray',vmin=0,vmax=1)
    marker(ax,x,y);save_fig(fig,output/'lidar.jpg')
    fig,ax=axes(context);base=read_window(WORK['terrain'],context,pixels=(500,500))
    ax.imshow(base,extent=(context[0],context[2],context[1],context[3]),origin='upper',cmap='Greys',alpha=.22)
    draw_geometries(ax,context,attrs);marker(ax,x,y)
    # Label only the target's channel and receiving storage, not every nearby feature.
    ax.text(.02,.98,'Teal: mapped reaches\nBlue: mapped storage outlines',transform=ax.transAxes,va='top',fontsize=8,
            bbox={'facecolor':'white','alpha':.9,'edgecolor':'none'})
    save_fig(fig,output/'network.jpg')
    fig,ax=axes(local);ax.imshow(np.where(valid,shade,np.nan),extent=(local[0],local[2],local[1],local[3]),origin='upper',cmap='gray',vmin=0,vmax=1,alpha=.55)
    wet=np.where(h>=.01,h,np.nan);image=ax.imshow(wet,extent=(local[0],local[2],local[1],local[3]),origin='upper',cmap='Blues',vmin=0,vmax=1,alpha=.88)
    fig.colorbar(image,ax=ax,fraction=.035,pad=.02,label='Simulated depth (m; >1 m clipped)')
    # Orthogonal glyphs correspond to sampled real east/south faces, not invented streamlines.
    stride=40;rs=np.arange(20,h.shape[0],stride);cs=np.arange(20,h.shape[1],stride)
    for rr in rs:
        for cc in cs:
            if not np.isfinite(h[rr,cc]) or h[rr,cc]<.01:continue
            xp=local[0]+(cc+.5)*.5;yp=local[3]-(rr+.5)*.5
            for q,dx,dy in [(qx[rr,cc],1,0),(qy[rr,cc],0,-1)]:
                if np.isfinite(q) and abs(q)*.5>=1e-5:
                    sign=1 if q>0 else -1
                    ax.annotate('',xy=(xp+dx*7*sign,yp+dy*7*sign),xytext=(xp,yp),arrowprops={'arrowstyle':'-|>','color':'#c94d00','lw':.8},zorder=8)
    marker(ax,x,y);save_fig(fig,output/'flow.jpg')
    # Two orthogonal transects through the marker, never called surveyed cross-sections.
    fig,ax=plt.subplots(figsize=(7.1,1.8),dpi=160);fig.subplots_adjust(left=.09,right=.98,bottom=.30,top=.9)
    stations=np.arange(-35,35.01,.5)
    for dx,dy,label,colour in [(1,0,'West to east','#007f82'),(0,1,'South to north','#a05224')]:
        points=list(zip(x+stations*dx,y+stations*dy));values=[]
        for v in WORK['terrain'].sample(points,masked=True): values.append(float(v[0]) if not np.ma.is_masked(v[0]) else np.nan)
        ax.plot(stations,values,label=label,color=colour,lw=1.3)
    ax.axvline(0,color='#d50042',lw=.8);ax.set_xlabel('Distance from marker (m)',fontsize=8);ax.set_ylabel('Terrain elevation (m)',fontsize=8)
    ax.tick_params(labelsize=8);ax.grid(alpha=.2);ax.legend(fontsize=8,loc='best',ncol=2)
    save_fig(fig,output/'profiles.jpg')
    return {'id':candidate['review_id'],'valid_terrain_fraction':float(valid.mean()),
        'images':[p.name for p in output.glob('*.jpg')], 'bytes':sum(p.stat().st_size for p in output.glob('*.jpg'))}


def polish_terrain(candidate):
    if not candidate.get('geometry'): return {'id':candidate['review_id'],'non_spatial':True}
    output=WORK['output']/'images'/candidate['review_id']
    x,y=TO_XY.transform(*candidate['geometry']['coordinates']);local=(x-110,y-110,x+110,y+110)
    z=read_window(WORK['terrain'],local);valid=np.isfinite(z)
    fill=np.where(valid,z,np.nanmedian(z) if valid.any() else 0)
    shade=LightSource(azdeg=315,altdeg=45).hillshade(fill,vert_exag=1,dx=.5,dy=.5)
    fig,ax=axes(local);ax.imshow(np.where(valid,shade,np.nan),extent=(local[0],local[2],local[1],local[3]),origin='upper',cmap='gray',vmin=0,vmax=1)
    marker(ax,x,y);save_fig(fig,output/'lidar.jpg')
    return {'id':candidate['review_id'],'terrain_panel':'native hillshade; no overlaid contour clutter'}


def overview(manifest):
    output=Path(manifest['output_directory']);bounds=manifest['bounds_xy'];model=Path(manifest['model_directory'])
    fig,ax=plt.subplots(figsize=(10.5,4),dpi=160);fig.subplots_adjust(left=.03,right=.99,top=.97,bottom=.1)
    with rasterio.open(model/'terrain.tif') as src:z=read_window(src,bounds,pixels=(1200,470))
    ax.imshow(z,extent=(bounds[0],bounds[2],bounds[1],bounds[3]),origin='upper',cmap='terrain',alpha=.65)
    rgba=plt.get_cmap('terrain')(np.clip((z-15)/25,0,1));rgba[~np.isfinite(z)]=[.92,.92,.92,1]
    base=Image.fromarray((rgba[:,:,:3]*255).astype('uint8'));draw=ImageDraw.Draw(base)
    # Broad locator only; the precise WGS84/UTM coordinates are printed on every point page.
    bx,by=base.width,base.height
    draw.line((35,by-25,35+2000/(bounds[2]-bounds[0])*bx,by-25),fill='black',width=4)
    font=ImageFont.truetype(str(Path(matplotlib.get_data_path())/'fonts/ttf/DejaVuSans.ttf'),20)
    draw.text((35,by-53),'2 km',fill='black',font=font,stroke_width=1,stroke_fill='white')
    draw.text((bx-45,12),'N',fill='black',font=font,stroke_width=1,stroke_fill='white')
    base.save(output/'locator_base.jpg','JPEG',quality=90)
    points=np.array([TO_XY.transform(*c['geometry']['coordinates']) for c in manifest['items'] if c.get('geometry')])
    ax.scatter(points[:,0],points[:,1],s=4,color='#007f82',alpha=.65)
    ax.set_xticks([]);ax.set_yticks([]);ax.set_aspect('equal');ax.set_title('')
    save_fig(fig,output/'regional_overview.jpg')


def render(manifest, workers=8, limit=None, polish=False):
    output=Path(manifest['output_directory']);items=manifest['items'][:limit] if limit else manifest['items']
    overview(manifest);results=[]
    if not 1 <= workers <= 40: raise ValueError('Use 1..40 rendering processes')
    with tempfile.TemporaryDirectory(prefix='qmodel-report-rasters-') as scratch:
        print('Staging immutable raster copies on local scratch for rendering; qmodel environment is unchanged.', flush=True)
        for name in (('terrain.tif',) if polish else ('terrain.tif', 'final.tif')):
            source=Path(manifest['model_directory'])/name; target=Path(scratch)/name
            shutil.copyfile(source,target)
            if target.stat().st_size != source.stat().st_size: raise ValueError('Incomplete raster scratch copy')
        with ProcessPoolExecutor(max_workers=workers,initializer=load_worker,initargs=(str(output/'manifest.json'),scratch)) as pool:
            futures=[pool.submit(polish_terrain if polish else render_item,c) for c in items]
            for f in as_completed(futures):
                results.append(f.result())
                if len(results)%50==0:print(f'Rendered {len(results)}/{len(items)} locations',flush=True)
    write(output/('terrain_polish_verification.json' if polish else 'render_verification_sample.json' if limit else 'render_verification.json'),results)
    return results


def paragraph(pdf,text,x,y,width,size=10,colour=INK):
    style=ParagraphStyle('p',fontName='Helvetica',fontSize=size,leading=size*1.35,textColor=colors.HexColor(colour))
    p=Paragraph(escape(str(text)).replace('\n','<br/>'),style);w,h=p.wrap(width,1000);p.drawOn(pdf,x,y-h);return y-h


def image(pdf,path,x,y,w,h):
    pdf.drawImage(_PDF_IMAGES.get(str(path),str(path)),x,y,width=w,height=h,preserveAspectRatio=True,anchor='c',mask='auto')


def header(pdf,title,subtitle):
    w,h=PAGE;pdf.setFillColor(colors.HexColor(INK));pdf.rect(0,h-67,w,67,fill=1,stroke=0)
    paragraph(pdf,title,28,h-18,w-56,17,'#ffffff');paragraph(pdf,subtitle,28,h-43,w-56,9,'#ffffff')


def footer(pdf,manifest,page):
    paragraph(pdf,f"{manifest['packet_id']} | Private site-expert review | Reference model, not validated predictions | Page {page}",28,21,PAGE[0]-56,7)


def cover(pdf,manifest,items,label):
    w,h=PAGE;header(pdf,'ANGKOR | Physical boundary and waterway review',label)
    y=paragraph(pdf,'Purpose: establish real openings, barriers, seasonal connections and defensible bed/water-level assumptions before interpreting retention or contaminant hotspots.',28,h-86,w-56,12)
    image(pdf,Path(manifest['output_directory'])/'regional_overview.jpg',28,315,w-56,150)
    lines=[f"This volume: {len(items)} items. Use each Review ID in the matching Excel response workbook.",
        'Priority groups: 1 first-test controls; 2 determine relevance; 3 interpretation checks; 4 deferred. Items within a group are tied.',
        'Mapped contacts are inspection candidates, not confirmed inlets/outlets or verified hydraulic openings. Coverage is not an exhaustive survey of every crossing.',
        f"Flow context: {manifest['context']['case']}, final state at {manifest['context']['time_s']:g} s; hypothetical initial water, no measured forcing. No residence-time or dead-zone result is asserted.",
        'Terrain: Huma-Num DTM, 0.5 m cells. Submerged bed, vertical datum/accuracy and acquisition date are unverified. Coordinates: WGS84 and UTM zone 48N.',
        'Satellite: Esri World Imagery tiles; retrieval date is recorded separately from unknown photo acquisition date. Modern imagery may differ from the terrain survey and historical landscape.',
        'Response: yellow Excel cells; choose Ready for completed rows, identify reviewer, basis and confidence. Unknown is acceptable. Add one photo/map/survey reference per Evidence row.',
        'Measurements: metres. Elevations require a named datum and method. Blank means not measured. No response automatically changes model geometry or forcing.']
    y=300
    for line in lines:y=paragraph(pdf,line,28,y,w-56,9)-7
    footer(pdf,manifest,1);pdf.showPage()


def item_pages(pdf,manifest,c,start_page,*,quick_review=None):
    output=Path(manifest['output_directory']);pics=output/'images'/c['review_id'];w,h=PAGE
    spatial=bool(c.get('geometry'));rid=c['review_id'];rank=c['ranking']['order']+1
    header(pdf,f"{rid} | {c['title']}",f"Work group {rank} | {c['candidate_type'].replace('_',' ')} | " + ('Field questions and satellite context' if spatial else 'Survey-wide data and assumptions'))
    if spatial:
        lon,lat=c['geometry']['coordinates'];x,y=TO_XY.transform(lon,lat)
        paragraph(pdf,f'Latitude {lat:.6f} N   Longitude {lon:.6f} E   |   UTM 48N: E {x:.2f} m, N {y:.2f} m',28,h-82,w-56,10)
        attrs=c.get('mapped_attributes',{}); facts=[]
        if attrs.get('contact_length_m') is not None:
            facts.append(f"Mapped contact length {attrs['contact_length_m']:.1f} m (not opening width)")
        if attrs.get('terrain_sample_m') is not None:
            facts.append(f"Terrain sample {attrs['terrain_sample_m']:.2f} m (not surveyed bed/crest; datum unverified)")
        if facts:paragraph(pdf,' | '.join(facts),28,h-103,w-56,9)
        image(pdf,pics/f'satellite_z{ZOOM}.jpg',28,133,487,325)
        paragraph(pdf,'SATELLITE | 240 x 160 m field view. Red marker is the review location; north is up.',28,128,487,8)
        paragraph(pdf,'Esri World Imagery: Esri, Vantor, Earthstar Geographics and GIS User Community. Photo date unverified; retrieval '+manifest.get('imagery_retrieved_date','recorded in provenance')+'.',28,101,487,8)
    else:
        paragraph(pdf,'SURVEY-WIDE QUESTION | No single coordinate applies. Identify the locations and dates to which your evidence refers.',28,h-82,w-56,10)
        image(pdf,output/'regional_overview.jpg',28,160,487,285)
        paragraph(pdf,'The review concerns information applying across a defined area, not an invented point on the map.',28,140,487,9)
    qy=h-116
    qy=paragraph(pdf,'QUICK CONFIRMATION' if quick_review else 'QUESTIONS FOR THE SITE EXPERT',537,qy,275,11)-13
    if quick_review:
        for number, (prompt, hint) in enumerate(quick_review, 1):
            qy=paragraph(pdf,f'{number}. {prompt}',537,qy,275,12)-5
            qy=paragraph(pdf,hint,537,qy,275,10)-16
    else:
        for number,q in enumerate(questions(c),1):qy=paragraph(pdf,f'{number}. {q}',537,qy,275,10)-15
    attrs=c.get('mapped_attributes',{})
    facts=[]
    for name,key in [('Channel','source_conduit_id'),('Storage','storage_id'),('Reach','reach_id')]:
        if attrs.get(key):facts.append(f'{name}: {attrs[key]}')
    if spatial:
        paragraph(pdf,'LOCATOR | Red ring within the supplied survey',537,242,275,8)
        image(pdf,output/'locator_base.jpg',537,104,275,125)
        b=manifest['bounds_xy'];iw,ih=1200,470;dw=275;dh=dw*ih/iw
        lx=537+(x-b[0])/(b[2]-b[0])*dw;ly=104+(125-dh)/2+(y-b[1])/(b[3]-b[1])*dh
        pdf.setStrokeColor(colors.white);pdf.setLineWidth(3);pdf.circle(lx,ly,3,stroke=1,fill=0)
        pdf.setStrokeColor(colors.HexColor('#d50042'));pdf.setLineWidth(1.3);pdf.circle(lx,ly,3,stroke=1,fill=0)
    if facts:paragraph(pdf,' | '.join(facts),28,65,w-56,8)
    instruction = (f'Use Answer 1 and Answer 2 in Excel row {rid}, or reply by email. A short phrase or Unknown is fine.'
                   if quick_review else
                   f'Enter answers in the Excel row {rid}. Record observations and uncertainty separately; Unknown is acceptable.')
    paragraph(pdf,instruction,28,45,w-56,9)
    footer(pdf,manifest,start_page);pdf.showPage()
    header(pdf,f'{rid} | Terrain, network and model evidence','Supporting material | All point views share the same marked location; map extents are labelled')
    if spatial:
        panels=[('network.jpg','MAPPED NETWORK | 700 m context','Mapped reaches (teal) and storage outlines (blue). Geometry alone does not establish a functioning connection.'),
                ('lidar.jpg','0.5 m TERRAIN | 220 m detail','Native 0.5 m hillshade; heights are in the profiles below. Grey/blank: NoData. Submerged bed and datum are unverified.'),
                ('flow.jpg',f"SIMULATED FLOW | t = {manifest['context']['time_s']:g} s",'Blue: simulated depth >=1 cm. Orange: sampled face flux >=1e-5 m3/s. Grey may be dry or NoData; no arrow is not proof of no flow.')]
        for index,(file,title,note) in enumerate(panels):
            xx=28+index*268;paragraph(pdf,title,xx,h-83,250,10)
            image(pdf,pics/file,xx,238,250,244);paragraph(pdf,note,xx,234,250,8)
        paragraph(pdf,'TERRAIN TRANSECTS THROUGH THE MARKER | Present ground surface; axes are geographical, not verified downstream directions.',28,195,w-56,9)
        image(pdf,pics/'profiles.jpg',28,45,520,130)
        note=c.get('note','Contact geometry is not a surveyed crest or culvert. Use field evidence to identify controls and seasonal exchange.')
        paragraph(pdf,note,565,165,245,8)
        paragraph(pdf,f"Selected model: {manifest['context']['case']} / final / {manifest['context']['time_s']:g} s. No measured stage, bathymetry or historical validation.",565,78,245,8)
    else:
        paragraph(pdf,'SUPPORTING CONTEXT',28,h-93,w-56,12)
        y=h-125
        for text in [c.get('note',''),
            'The existing DTM provides present terrain with 0.5 m cells. It does not by itself establish water-bottom geometry, control elevations or an absolute vertical datum.',
            'Regional assumed initial levels: each storage component uses terrain 25th percentile +0.15 m. Canals use local cross-section terrain 25th percentile +0.15 m, sampled every 10 m. These are not measured water surfaces. The regional outer edge is closed and NoData is impermeable; no rain, groundwater or observed regional inflows are included in this reference.',
            'The separate pulse crop has hypothetical stage clamps: north base 21.389368 m, peak +0.15 m, and cropped-moat outlets 20.675608 m. These values are assumptions, not site measurements.',
            'For usable evidence specify location, date/season, measurement method, units and vertical datum. Distinguish modern structures and alterations from the historical period of interest.',
            'For the first exploratory throughflow test, documented alternative scenarios are acceptable where observations are missing. Confirming a reviewer response does not scientifically validate a scenario.']:
            y=paragraph(pdf,text,28,y,w-56,12)-20
    footer(pdf,manifest,start_page+1);pdf.showPage()


def pdf_volume(manifest,items,path,label):
    pdf=canvas.Canvas(str(path),pagesize=PAGE,pageCompression=1)
    pdf.setTitle(label);pdf.setAuthor('Angkor waterways research | site-expert review')
    cover(pdf,manifest,items,label)
    for index,c in enumerate(items):
        pdf.bookmarkPage(c['review_id']);pdf.addOutlineEntry(c['review_id']+' '+c['title'],c['review_id'])
        item_pages(pdf,manifest,c,2+index*2)
    pdf.save()


def assemble(manifest):
    output=Path(manifest['output_directory']);verified=json.loads((output/'render_verification.json').read_text())
    imagery=json.loads((output/'imagery_provenance.json').read_text());manifest['imagery_retrieved_date']=imagery['retrieved_utc'][:10]
    by_id={x['id']:x for x in verified};items=manifest['items']
    if set(by_id)!={c['review_id'] for c in items}:raise ValueError('Not all locations rendered; refusing incomplete report')
    for c in items:
        c['report_terrain_coverage']=by_id[c['review_id']].get('valid_terrain_fraction')
        c['review_questions']=questions(c)
    global _PDF_SCRATCH, _PDF_IMAGES
    _PDF_SCRATCH=tempfile.TemporaryDirectory(prefix='qmodel-report-pdf-images-')
    paths=[output/'regional_overview.jpg',output/'locator_base.jpg']
    for c in items:
        if c.get('geometry'):
            paths.extend(output/'images'/c['review_id']/name for name in
                (f'satellite_z{ZOOM}.jpg','network.jpg','lidar.jpg','flow.jpg','profiles.jpg'))
    def cache_image(source):
        target=Path(_PDF_SCRATCH.name)/source.relative_to(output);target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(source.read_bytes());return str(source),str(target)
    print(f'Staging {len(paths)} report images from shared storage...',flush=True)
    with ThreadPoolExecutor(max_workers=24) as pool:
        for i,pair in enumerate(pool.map(cache_image,paths),1):
            _PDF_IMAGES[pair[0]]=pair[1]
            if i%500==0:print(f'PDF image cache {i}/{len(paths)}',flush=True)
    priority=[c for c in items if c['ranking']['order']==0]
    others=[c for c in items if c not in priority]
    others.sort(key=lambda c:(int(TO_XY.transform(*c['geometry']['coordinates'])[0]//1000) if c.get('geometry') else 0,
                              int(TO_XY.transform(*c['geometry']['coordinates'])[1]//1000) if c.get('geometry') else 0,c['review_id']))
    groups=[priority];current=[];size=0
    for c in others:
        estimate=max(100000,by_id[c['review_id']].get('bytes',500000)-100000) if c.get('geometry') else 100000
        if current and (len(current)>=35 or size+estimate>8_000_000):groups.append(current);current=[];size=0
        current.append(c);size+=estimate
    if current:groups.append(current)
    files=[]
    for number,group in enumerate(groups):
        name='Angkor_PRIORITY_first_test.pdf' if number==0 else f'Angkor_sites_{number:02d}.pdf'
        label='Priority packet | First-test controls' if number==0 else f'Regional site review | Volume {number:02d}'
        path=output/name
        for index,c in enumerate(group):c['pdf_file']=name;c['pdf_page']=2+index*2
        pdf_volume(manifest,group,path,label)
        if path.stat().st_size>12_000_000:raise ValueError(f'PDF too large for email: {name}; reduce group size')
        files.append({'file':name,'bytes':path.stat().st_size,'items':len(group),'pages':1+len(group)*2})
        build_workbook(manifest,group,output/name.replace('.pdf','_responses.xlsx'))
        print(f'{name}: {len(group)} reviews, {path.stat().st_size/1e6:.2f} MB',flush=True)
    manifest['volumes']=files
    write(output/'manifest.json',manifest);write(PACKETS/manifest['packet_id']/'manifest.json',manifest)
    build_workbook(manifest,items,output/'Angkor_ALL_review_responses.xlsx')
    with (output/'Review_index.tsv').open('w',newline='',encoding='utf-8-sig') as stream:
        writer=csv.writer(stream,delimiter='\t');writer.writerow(['Review ID','Work group','Item','Latitude','Longitude','PDF file','PDF page','Item ID'])
        for c in items:
            xy=c['geometry']['coordinates'] if c.get('geometry') else [None,None]
            writer.writerow([c['review_id'],c['ranking']['order']+1,c['title'],xy[1],xy[0],c['pdf_file'],c['pdf_page'],c['id']])
    finalize(manifest)
    return files


def finalize(manifest):
    output=Path(manifest['output_directory']);files=manifest['volumes'];items=manifest['items']
    if not files:raise ValueError('No completed PDF volumes to finalize')
    # Full combined report for local searching, not email; volumes are the shareable artifacts.
    import pymupdf
    combined=pymupdf.open();toc=[];offset=0
    for index,info in enumerate(files,1):
        with pymupdf.open(output/info['file']) as source:
            combined.insert_pdf(source)
            toc.append([1,info['file'],offset+1])
            for level,title,page in source.get_toc():toc.append([level+1,title,offset+page])
            offset+=len(source)
        if index%10==0:print(f'Combined reference {index}/{len(files)} volumes',flush=True)
    combined.set_toc(toc)
    combined.save(output/'Angkor_COMPLETE_review_report.pdf',garbage=0,deflate=False);combined.close()
    readme=f'''ANGKOR SITE-EXPERT REVIEW | {manifest['packet_id']}

Start with Angkor_PRIORITY_first_test.pdf and its matching _responses.xlsx.
Regional PDF volumes each include a matching workbook. Send only the volume(s)
relevant to a reviewer. Every PDF is under 12 MB; do not email the large COMPLETE PDF.
The ALL workbook and Review_index.tsv link every Review ID to its exact PDF page.

Scope: {len(items)} current candidates, including {sum(bool(c.get('geometry')) for c in items)}
spatial points and two survey-wide assumption prompts. This is the existing mapped
contact inventory plus curated/saved items, not an exhaustive inventory of crossings.
All images are real geospatial data renders (no generated or invented landscape).
Satellite: Esri World Imagery, retrieved for this packet; photo acquisition date
unverified. Full source/individual tile hashes are in imagery_provenance.json.
Survey: supplied Huma-Num 0.5 m DTM and mapped water features. Terrain is not
verified bathymetry; datum and acquisition date remain unconfirmed.
Flow: {manifest['context']['case']}, final t={manifest['context']['time_s']} s,
exploratory assumed-water relaxation. It is not observed flow, calibrated
hydraulics, a historical reconstruction, or a residence-time/dead-zone result.

REVIEWER: Work in the yellow response cells, using the Review ID shown in the PDF.
Answer Questions 1-4; Unknown is useful. Submit response=Ready only on completed
rows. Supply reviewer, review date (YYYY-MM-DD), evidence basis and confidence.
Add photos/maps/survey references as separate Evidence rows, with the same Review ID.
Keep identity columns unchanged. The workbook is sortable/filterable. Identity fields are kept on Sites;
import independently validates IDs and coordinates.
Record lengths in metres; elevations require an explicit vertical datum/method.
Return the workbook plus referenced photos or supporting documents by email.

MODEL TEAM: Preview returned workbook (no writes):
mamba activate qmodel
python scripts/import_site_reviews.py returned.xlsx
Explicit apply after reviewing preview:
python scripts/import_site_reviews.py returned.xlsx --apply --expected-revision N
Use the revision printed by preview. Formula/ID/coordinate/source conflicts,
invalid measurements or missing required fields reject the batch atomically.
Imported responses append to the independent ledger and preserve existing
assessments. They never alter model geometry/terrain/forcing or launch a run.
Reimporting identical responses is idempotent. Multiple experts can respond to
the same point. Reconcile their evidence before changing any model scenario.
'''
    (output/'README.txt').write_text(readme)
    email_dir=output/'Email packages';email_dir.mkdir(exist_ok=True)
    reviewer_note='''ANGKOR WATERWAY SITE REVIEW

1. Open the PDF. Each point has a Review ID, coordinates, imagery, mapped
   geometry, terrain, provisional simulated-flow context, and four questions.
2. Open the matching workbook. Fill yellow cells in Responses for the same
   Review ID. Questions are also listed on the Questions sheet.
3. Use Unknown when evidence is insufficient. Leave unmeasured numeric fields
   blank. Elevations require a named vertical datum; all measurements are metres.
4. Add one photo/map/survey reference per Evidence row. Keep each Review ID.
5. Identify reviewer, review date, evidence basis and confidence. Set Submit
   response to Ready on rows you want returned, and email the completed workbook
   with referenced supporting files. Leave untouched rows Pending.

Mapped connections and simulated flow are not established field facts.
Distinguish present observations from historical interpretations and specify
dates/seasons. Source imagery dates, terrain datum and submerged bed are uncertain.
The form records evidence; it does not automatically change any model.
'''
    for info in files:
        pdf_name=info['file'];wb_name=pdf_name.replace('.pdf','_responses.xlsx')
        with zipfile.ZipFile(email_dir/pdf_name.replace('.pdf','.zip'),'w',zipfile.ZIP_DEFLATED) as archive:
            archive.write(output/pdf_name,pdf_name);archive.write(output/wb_name,wb_name)
            archive.writestr('READ_ME_FIRST.txt',reviewer_note)
    (output/'EMAIL_DRAFT.txt').write_text('''Subject: Angkor waterway connections - request for site-expert review

Please review the attached locations using the illustrated PDF and matching
Excel response form. We need to establish physical openings, barriers, seasonal
connections, and the evidence for bed and water-level assumptions before using
the exploratory model to interpret retention or high-residence-time areas.

Each location has a Review ID linking the PDF and response row. Please enter
observations and uncertainty separately; Unknown is a useful response. Include
dated photographs, survey references or historical records where available.
Only mark completed response rows Ready, and return the workbook with any
supporting files. The yellow cells are editable; keep identity columns intact.

Thank you.
''')
    return files


def verify(manifest):
    import pymupdf as fitz
    from openpyxl import load_workbook
    output=Path(manifest['output_directory']);pages=0;seen=[];results=[]
    spatial=[c for c in manifest['items'] if c.get('geometry')]
    def image_check(c):
        folder=output/'images'/c['review_id']
        for name in (f'satellite_z{ZOOM}.jpg','network.jpg','lidar.jpg','flow.jpg','profiles.jpg'):
            with Image.open(folder/name) as im:
                if im.width<500 or im.height<200:raise ValueError(f'Undersized review image: {c["review_id"]} {name}')
                if name.startswith('satellite'):
                    a=np.asarray(im.convert('RGB').resize((100,70))).astype(float)
                    if np.mean(a.max(axis=2)-a.min(axis=2))<1.5:raise ValueError('Unavailable/grey satellite photo in final packet')
        return c['review_id']
    with ThreadPoolExecutor(max_workers=24) as pool:
        for i,_ in enumerate(pool.map(image_check,spatial),1):
            if i%200==0:print(f'Verified photo/map content {i}/{len(spatial)}',flush=True)
    for volume in manifest['volumes']:
        with fitz.open(output/volume['file']) as pdf:
            if len(pdf)!=volume['pages']:raise ValueError('PDF page count mismatch')
            for c in [c for c in manifest['items'] if c['pdf_file']==volume['file']]:
                page=pdf[c['pdf_page']-1];text=page.get_text()
                if c['review_id'] not in text:raise ValueError('Missing review ID on indexed page')
                if c.get('geometry'):
                    lon,lat=c['geometry']['coordinates']
                    if f'{lat:.6f}' not in text or f'{lon:.6f}' not in text:raise ValueError('Missing/mismatched printed coordinates')
                if c.get('geometry') and len(page.get_images())<1:raise ValueError('Missing satellite image')
                if c.get('geometry') and len(pdf[c['pdf_page']].get_images())<4:raise ValueError('Missing supporting maps/profile')
                seen.append(c['id'])
            for page in pdf:
                for word in page.get_text('words'):
                    if word[0]<0 or word[1]<0 or word[2]>page.rect.width+.1 or word[3]>page.rect.height+.1:
                        raise ValueError(f'Clipped PDF text: {volume["file"]} page {page.number+1}')
            pages+=len(pdf)
        results.append(volume)
    if len(seen)!=len(set(seen)) or set(seen)!={c['id'] for c in manifest['items']}:raise ValueError('Missing or duplicated review item')
    workbook=load_workbook(output/'Angkor_ALL_review_responses.xlsx',read_only=False)
    if workbook['Responses'].max_row!=len(seen)+1:raise ValueError('Response row count mismatch')
    if {r[0] for r in workbook['Responses'].iter_rows(min_row=2,values_only=True)}!={c['review_id'] for c in manifest['items']}:
        raise ValueError('Workbook/PDF Review IDs differ')
    if {r[0] for r in workbook['Sites'].iter_rows(min_row=2,values_only=True)}!={c['review_id'] for c in manifest['items']}:
        raise ValueError('Missing workbook site metadata')
    if any(c.data_type=='f' for ws in workbook for row in ws for c in row):raise ValueError('Unexpected workbook formula')
    # Freeze the questions actually issued, so later code changes cannot change
    # the meaning of an expert's numbered answers on import.
    issued={c['review_id']:{} for c in manifest['items']}
    for rid,number,question in workbook['Questions'].iter_rows(min_row=2,values_only=True):
        if rid not in issued or number in issued[rid]:raise ValueError('Invalid question-to-item mapping')
        issued[rid][number]=question
    for c in manifest['items']:
        if set(issued[c['review_id']])!={1,2,3,4}:raise ValueError('Missing review questions')
        c['review_questions']=[issued[c['review_id']][n] for n in range(1,5)]
    write(output/'manifest.json',manifest);write(PACKETS/manifest['packet_id']/'manifest.json',manifest)
    for info in manifest['volumes']:
        with zipfile.ZipFile(output/'Email packages'/info['file'].replace('.pdf','.zip')) as archive:
            if archive.testzip() is not None:raise ValueError('Corrupted email package')
        if (output/'Email packages'/info['file'].replace('.pdf','.zip')).stat().st_size>12_000_000:
            raise ValueError('Email package exceeds 12 MB')
    record={'status':'passed','items':len(seen),'pdf_pages':pages,'email_volumes':len(results),
        'maximum_pdf_bytes':max(v['bytes'] for v in results),'source_digest':manifest['source_digest'],
        'checks':['Complete one-to-one item coverage','Unique stable review IDs','All indexed pages contain correct IDs',
                  'Real photo content and image dimensions','Printed WGS84 coordinates match item',
                  'Satellite and support maps embedded','No PDF text outside page bounds','Workbook row count/IDs',
                  'No workbook formulas','All email PDFs/ZIPs below 12 MB','Email ZIP integrity']}
    write(output/'verification.json',record)
    hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir() if p.suffix in ('.pdf','.xlsx','.tsv','.txt')}
    write(output/'artifact_sha256.json',hashes);print(json.dumps(record),flush=True)
    write(PACKETS/'latest.json',{'packet_id':manifest['packet_id'],'verified_utc':review.utc(),'source_digest':manifest['source_digest']})


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('phase',choices=['prepare','fetch','sample','render','polish','assemble','finalize','verify'])
    parser.add_argument('--case',default='hydraulics_gpu');parser.add_argument('--output',type=Path);parser.add_argument('--workers',type=int,default=8);parser.add_argument('--limit',type=int)
    args=parser.parse_args()
    if args.phase=='prepare':prepare(args.case,args.output);return
    if args.output is None:parser.error('--output is required after prepare')
    manifest=json.loads((args.output/'manifest.json').read_text())
    if args.phase=='fetch':fetch_imagery(manifest,args.limit)
    elif args.phase=='sample':
        render(manifest,2,3)
        target=args.output/'_quality_checks';target.mkdir(exist_ok=True)
        pdf_volume(manifest,manifest['items'][:3],target/'priority_preview.pdf','Priority preview - layout check')
    elif args.phase=='render':render(manifest,args.workers,args.limit)
    elif args.phase=='polish':render(manifest,args.workers,polish=True)
    elif args.phase=='assemble':assemble(manifest)
    elif args.phase=='finalize':finalize(manifest)
    else:verify(manifest)


if __name__=='__main__':main()
