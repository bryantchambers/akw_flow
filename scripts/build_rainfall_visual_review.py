#!/usr/bin/env python3
"""Verify live rainfall views and write a private, illustrated inspection report.

Uses existing saved results only; does not submit simulations or alter model data.
Run in the durable qmodel environment, with the dashboard listening on port 9090.
"""
import argparse
import hashlib
import json
import math
import shutil
import time
import urllib.request
from io import BytesIO
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

import numpy as np
from matplotlib import font_manager
import rasterio
from PIL import Image as PILImage, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright
from pyproj import Transformer
from rasterio.windows import Window
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)
from shapely.geometry import shape

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / 'knowledge/Fixed-terrain model/Rainfall scenario review'
CHROME = Path('/home/gfx654/.cache/ms-playwright/chromium-1234/chrome-linux64/chrome')
TO_UTM = Transformer.from_crs(4326, 32648, always_xy=True)
TO_GEO = Transformer.from_crs(32648, 4326, always_xy=True)


def fetch(base, path):
    with urllib.request.urlopen(base + path, timeout=60) as response:
        assert response.status == 200
        return json.load(response)


def choose_detail(cases):
    """Pick a reproducible window with many changed reaches; no new topology."""
    features = json.loads((cases[-1]['path'] / 'network/reaches.geojson').read_text())['features']
    changed = [f for f in features if f['properties'].get('rainfall_comparison')
               in ('newly directional', 'reversed direction')]
    xy = np.array([TO_UTM.transform(*shape(f['geometry']).interpolate(.5, normalized=True).coords[0])
                   for f in changed or features])
    bins = np.floor(xy / 750).astype(int)
    unique, counts = np.unique(bins, axis=0, return_counts=True)
    selected = unique[counts.argmax()]
    center = xy[(bins == selected).all(axis=1)].mean(axis=0)
    bounds = [list(reversed(TO_GEO.transform(center[0] - 650, center[1] - 450))),
              list(reversed(TO_GEO.transform(center[0] + 650, center[1] + 450)))]
    return center, bounds


def choose_native_cell(case, control, center):
    """Find a real, wet, moderate-flow face near the matched reach window."""
    with rasterio.open(case['path'] / 'final.tif') as src:
        r, c = src.index(*center)
        r0, c0 = max(0, r - 500), max(0, c - 500)
        window=Window(c0, r0, min(1000, src.width-c0), min(1000, src.height-r0))
        a = src.read((1, 2, 3), window=window)
        with rasterio.open(control['path'] / 'final.tif') as ref:
            b=ref.read((1,2,3),window=window)
        q = np.maximum(np.abs(a[1]), np.abs(a[2])) * .5
        q0=np.maximum(np.abs(b[1]),np.abs(b[2]))*.5
        good = (a[0] >= .05) & (a[0] <= 1) & (q >= .0001) & (q <= .01) & (b[0]>=.05) & (q0>=.0001) & (q0<=.01)
        rr, cc = np.nonzero(good)
        if not len(rr):
            raise RuntimeError('No suitable moderate-flow native inspection cell')
        i = np.argmin((rr + r0 - r)**2 + (cc + c0 - c)**2)
        row, col = int(rr[i] + r0), int(cc[i] + c0)
        lon, lat = TO_GEO.transform(*src.xy(row, col))
        return {'row': row, 'col': col, 'lon': lon, 'lat': lat}


def settle(page):
    """Wait for the latest face/network requests and visible raster tiles."""
    page.evaluate('async () => {await loadNetwork(); await loadFaces();}')
    page.wait_for_function("window.regionalNativeFacesReady && window.waterNetworkReady", timeout=120000)
    page.wait_for_function("""() => [heightLayer,outputLayer].filter(x=>x&&map.hasLayer(x)).every(
        x=>!x.isLoading() && Object.values(x._tiles).filter(t=>t.current).every(
          t=>t.loaded&&t.el.complete&&t.el.naturalWidth>0))""", timeout=120000)
    # Allow the canvas renderer's animation frame to commit after final API response.
    page.evaluate('() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')


def capture(page, output, name):
    settle(page)
    page.screenshot(path=str(output / (name + '.png')), full_page=False)
    page.locator('#map').screenshot(path=str(output / (name + '-map.png')))
    return page.evaluate("""() => ({
      case:state.case,snapshot:document.querySelector('#native-snapshot').value,
      center:[map.getCenter().lat,map.getCenter().lng],zoom:map.getZoom(),
      face_mode:lastFaceData.mode,available_faces:lastFaceData.faces.length,
      grid_lines:lastFaceData.grid_lines.length,
      reach_graphics:reachGroup.getLayers().length,
      tile_layers:[heightLayer,outputLayer].filter(x=>x&&map.hasLayer(x)).map(x=>({
        tiles:Object.values(x._tiles).filter(t=>t.current).length,
        loaded:Object.values(x._tiles).filter(t=>t.current&&t.loaded&&t.el.complete&&t.el.naturalWidth>0).length})),
      comparison:document.querySelector('#rainfall-comparison').textContent,
      quality:document.querySelector('#native-quality').textContent,
      face_status:document.querySelector('#native-face-status').textContent
    })""")


def contact_sheet(cases, output, kind):
    font = ImageFont.truetype(font_manager.findfont('DejaVu Sans'), 25)
    thumb_w, thumb_h = 690, 450
    sheet = PILImage.new('RGB', (3*thumb_w, 2*(thumb_h+65)), '#f5f7f6')
    draw = ImageDraw.Draw(sheet)
    for i, case in enumerate(cases):
        image = PILImage.open(output / f"{case['id']}-{kind}-map.png").convert('RGB')
        image.thumbnail((thumb_w-16, thumb_h-8))
        x, y = (i % 3)*thumb_w, (i // 3)*(thumb_h+65)
        label = f"{case['rate']:g} mm/h | 10 min | {case['total']:g} mm"
        draw.text((x+10, y+10), label, font=font, fill='#174c50')
        sheet.paste(image, (x+(thumb_w-image.width)//2, y+60))
    file = output / f'{kind}-comparison.png'
    sheet.save(file)
    return file


def write_report(cases, audit, output, base):
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name='SmallReview', fontSize=9, leading=12, spaceAfter=7))
    styles['Title'].fontSize = 22
    styles['Title'].leading = 27
    styles['Heading2'].textColor = colors.HexColor('#155b61')
    pdf = output / 'Rainfall_scenario_visual_review.pdf'
    doc = SimpleDocTemplate(str(pdf), pagesize=landscape(A4), leftMargin=30, rightMargin=30,
                            topMargin=25, bottomMargin=28, title='Angkor rainfall scenario visual review')
    width = landscape(A4)[0]-60
    story = []
    def para(text):
        story.append(Paragraph(text, styles['SmallReview']))
    def heading(text):
        story.append(Paragraph(text, styles['Heading2']))
    def pic(file, target_width, max_height=360):
        with PILImage.open(file) as im:
            w, h = im.size
            preview=im.convert('RGB')
        preview.thumbnail((1800,1400))
        buffer=BytesIO()
        preview.save(buffer,format='JPEG',quality=90,subsampling=0,optimize=True)
        buffer.seek(0)
        factor = min(target_width/w, max_height/h)
        return Image(buffer, width=w*factor, height=h*factor)
    def table(rows, widths=None):
        rows = [[Paragraph(escape(str(x)), styles['SmallReview']) for x in row] for row in rows]
        t = Table(rows, colWidths=widths, repeatRows=1, hAlign='LEFT')
        t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#e0eeec')),
                              ('VALIGN',(0,0),(-1,-1),'TOP'),('GRID',(0,0),(-1,-1),.3,colors.HexColor('#aac4c1')),
                              ('TOPPADDING',(0,0),(-1,-1),5),('BOTTOMPADDING',(0,0),(-1,-1),3)]))
        story.append(t)
    story.append(Paragraph('Rainfall scenarios: live viewer and visual review', styles['Title']))
    para(f"Checked {escape(audit['checked_utc'])}. Suite {escape(audit['suite_id'])}. "
         'Six saved, independent 600-second runs; actual 0.5 m model spacing across 93.08 km². '
         'These are screenshots of the live dashboard, not separately reconstructed model maps.')
    heading('Live status and what to open')
    para(f"The server answered its health check, and all six scenarios loaded their selected-case metadata, "
         f"reach layer, final-state depth tiles and flow faces. Browser JavaScript errors: {len(audit['javascript_errors'])}. "
         f"Open <link href='{base}/regional-terrain' color='blue'>{base}/regional-terrain</link> "
         'through your usual server address or SSH forwarding. A localhost check verifies the server-side application; '
         'it does not independently verify the connection from your computer.')
    para('<b>Ports:</b> the service listens on remote port 9090. Local port 9091 is valid if your SSH tunnel '
         'forwards it to remote port 9090. There is no service on remote port 9091. '
         'Navigation now labels the main workspace <b>Regional flow &amp; rainfall</b> and the small-area tests '
         '<b>Pilot diagnostics</b>; screenshots below preserve the labels present when captured.')
    para('The service was restarted after enabling persistent HTTP connections, increasing the map-request '
         'listen queue, and compressing JSON map geometry. The host had ample available memory and CPU '
         'capacity during inspection; these checks do not establish the condition of a remote SSH tunnel.')
    para('<b>Important:</b> the initial dropdown choice is the older <b>60-second GPU reference</b>. '
         'Choose a <b>10-minute rainfall case</b> under <b>Rainfall scenarios → Verified result to inspect</b>. '
         'Use the <b>0 mm/h · 10 min</b> case as the comparison control. The models are already saved; selection does not rerun the solver.')
    table([['Rain mm/h','Rain total mm','Consistent reaches','Newly consistent','Reversed','Area ≥10 cm km²','Fast-face warnings']] +
          [[f"{c['rate']:g}",f"{c['total']:.2f}",c['summary']['coupling']['same-direction flux at three sections'],
            c['summary']['reach_comparison']['directional_class_changes']['newly_directional'],
            c['summary']['reach_comparison']['directional_class_changes']['reversed_direction'],
            f"{c['summary']['raster_comparison']['area_at_or_above_depth_m_m2']['0.1']/1e6:.2f}",
            f"{c['summary']['regime_review_faces']:,}"] for c in cases],
          [width*x for x in [.11,.12,.15,.15,.1,.16,.21]])
    para('Areas are final-snapshot totals including assumed initial water, not newly flooded areas. '
         'Fast-face warnings count faces at least 1 cm deep with Froude >1; the local-inertial solver needs regime review there.')
    heading('Review sequence')
    para('1. Compare the regional panels at the same extent. Blue includes shallow rain film (display threshold 1 mm), '
         'so use the deeper-area table before interpreting flooding.<br/>'
         '2. Click <b>Reach network view</b> to remove imagery and terrain. Green = newly consistent direction; '
         'magenta = reversed; orange = consistent; grey = lost consistency; cyan = other candidate reach geometry. '
         'Arrows on a reach require matching flux direction at three cross-sections.<br/>'
         '3. Zoom into the same channel. At cell zoom the grid and orange native-face arrows show actual 0.5 m cells; '
         'overview maps cannot display every cell. Click a cell for numerical depth, terrain, stage and flux.')

    for kind, title in [('overview','All six cases: matched regional depth / imagery views'),
                        ('network','All six cases: matched channel-network detail')]:
        story.append(PageBreak());heading(title)
        story.append(pic(output/f'{kind}-comparison.png', width, 430))
        para('All panels use the same extent within this page and the same depth colours (0–1 m, square-root scale, '
             'clipped; depths <1 mm hidden). Network detail is selected reproducibly from the 750 m bin with the '
             'most newly consistent or reversed reach midpoints in the 100 mm/h case. It is an inspection example, '
             'not a statistically representative sample or a validated contamination hotspot.')

    for c in cases:
        story.append(PageBreak());heading(f"{c['rate']:g} mm/h for 10 minutes | accumulated rain {c['total']:.2f} mm")
        row = [[pic(output/f"{c['id']}-overview-map.png", width/2-8, 265),
                pic(output/f"{c['id']}-network-map.png", width/2-8, 265)]]
        story.append(Table(row, colWidths=[width/2,width/2]))
        para('<b>Left:</b> regional depth over imagery and terrain. <b>Right:</b> the same channel window for every case, '
             'with imagery and terrain hidden so reach paths and arrows are readable. These two panels have different scales; '
             'compare left with left and right with right across cases. Original full dashboard captures are in the PNG files.')
        para(escape(c['captures']['overview']['comparison']))
        para(escape(c['captures']['overview']['quality']))
        checks=c['api_checks']
        para(f"<b>Load checks:</b> selected case {escape(c['directory'])}; final state; {checks['reaches']} reach features; "
             f"{checks['face_count']} representative faces available at the regional extent; "
             f"point depth {checks['point']['water_depth_m']:.6f} m at the common native-cell inspection location. "
             'Both visible raster layers completed loading in each capture.')

    story.append(PageBreak());heading('Actual 0.5 m cells: same location, control versus stress case')
    story.append(Table([[pic(output/'r0-native-map.png',width/2-8,280),
                         pic(output/'r100-native-map.png',width/2-8,280)]],colWidths=[width/2,width/2]))
    for c in [cases[0], cases[-1]]:
        p=c['api_checks']['point'];cap=c['captures']['native']
        para(f"<b>{c['rate']:g} mm/h:</b> native row {p['row']}, column {p['col']}; depth {p['water_depth_m']:.6f} m; "
             f"terrain {p['terrain_elevation_m']:.4f} m; stage {p['water_stage_m']:.4f} m; "
             f"east Q {p['east_face_discharge_m3_s']:.4g} m³/s; south Q {p['south_face_discharge_m3_s']:.4g} m³/s. "
             f"Display mode: {cap['face_mode']}; {cap['available_faces']} qualifying faces, {cap['grid_lines']} grid lines.")
    para('Left = zero-rain 600-second control; right = 100 mm/h, 600-second stress case. Each square is a native cell, '
         'not a 0.5 m reach. Orange segments/arrows show face discharge; the blue fill is depth. '
         'Separate east/south face components can form crossed arrows; these are not drawn streamlines. '
         'This moderate-flow location was chosen automatically near the channel-detail window, not from a measured spillway.')
    para('<b>Interpretation limits:</b> uniform rain; identical hypothetical initial water; no infiltration; closed survey '
         'perimeter; no groundwater or observed external inflows; fixed terrain and unverified submerged bed/crests. '
         'Results are end-of-event snapshots, not peak inundation maps. Unit tracer is a numerical routing check. '
         'These screenshots do not establish bacterial or chemical hotspots. High-Froude areas need review before quantitative interpretation.')
    para('Audit: live_verification.json. Per-case source summaries: scenario_summaries.json. Full table: comparison.csv. '
         'Screenshots retain source mapping and are private project derivatives; they remain outside Git.')
    def footer(canvas, document):
        canvas.setFont('Helvetica',8);canvas.setFillColor(colors.HexColor('#49656a'))
        canvas.drawString(30,14,'Private research review | saved rainfall sensitivity screen | not calibrated flood or hotspot predictions')
        canvas.drawRightString(landscape(A4)[0]-30,14,str(document.page))
    doc.build(story,onFirstPage=footer,onLaterPages=footer)
    return pdf


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url',default='http://127.0.0.1:9090')
    parser.add_argument('--output',type=Path,default=DEFAULT_OUTPUT)
    args=parser.parse_args();base=args.base_url.rstrip('/');output=args.output.resolve()
    # Keep restricted derivatives inside the existing ignored inspection folder.
    if not output.is_relative_to((ROOT/'knowledge/Fixed-terrain model').resolve()):
        raise ValueError('Use an output directory under knowledge/Fixed-terrain model')
    output.mkdir(parents=True,exist_ok=True)
    health=fetch(base,'/healthz');assert health['status']=='ok'
    suite=fetch(base,'/api/rainfall-scenarios/status')['suite']
    assert suite['status']=='complete' and len(suite['cases'])==6
    cases=[]
    for c in suite['cases']:
        assert c['status']=='complete'
        path=ROOT/'assets/private/water_system'/c['directory']
        summary=json.loads((path/'scenario_summary.json').read_text())
        verification=json.loads((path/'verification.json').read_text())
        assert verification['status']=='passed',verification['status']
        cases.append({'id':c['id'],'directory':c['directory'],'rate':c['rainfall_mm_hr'],
                      'total':c['total_rainfall_mm'],'path':path,'summary':summary,'captures':{}})
    center,bounds=choose_detail(cases);native=choose_native_cell(cases[-1],cases[0],center)
    suite_id=cases[0]['summary']['suite_id']
    audit={'checked_utc':datetime.now(timezone.utc).isoformat(),'suite_id':suite_id,
           'health_before':health,'base_url':base,'javascript_errors':[],'http_failures':[],
           'request_failures':[],'detail_bounds':bounds,'native_cell':native,'cases':[]}
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=str(CHROME),headless=True,args=['--no-sandbox'])
        page=browser.new_page(viewport={'width':1800,'height':1080},device_scale_factor=1)
        page.on('pageerror',lambda e:audit['javascript_errors'].append(str(e)))
        page.on('response',lambda r:audit['http_failures'].append({'url':r.url,'status':r.status}) if r.status>=400 else None)
        page.on('requestfailed',lambda r:audit['request_failures'].append({'url':r.url,'failure':r.failure}))
        navigation_started=time.monotonic()
        page.goto(base+'/regional-terrain',wait_until='domcontentloaded',timeout=120000)
        page.wait_for_function('window.rainfallCatalogReady&&window.regionalNativeReady&&window.waterNetworkReady',timeout=120000)
        audit['initial_view_ready_seconds']=round(time.monotonic()-navigation_started,3)
        options=page.locator('#rainfall-case option').evaluate_all('(o)=>o.map(x=>({value:x.value,disabled:x.disabled}))')
        assert len([o for o in options if o['value'] and not o['disabled']])==6
        audit['enabled_rainfall_options']=6
        for c in cases:
            started=time.monotonic();page.select_option('#rainfall-case',c['directory'])
            page.wait_for_function('(name)=>state.case===name&&window.regionalNativeReady&&window.waterNetworkReady',arg=c['directory'],timeout=120000)
            assert page.locator('#native-snapshot').input_value()=='final'
            # Reset all display settings so each case is compared like for like.
            page.evaluate("""() => {
              document.querySelector('#native-imagery').checked=true;
              document.querySelector('#native-height').checked=true;
              document.querySelector('#native-water').checked=true;
              document.querySelector('#native-arrows').checked=true;
              document.querySelector('#native-overview-faces').checked=false;
              document.querySelector('#native-metric').value='depth';
              document.querySelector('#native-height-alpha').value='40';
              document.querySelector('#native-output-alpha').value='80';
              map.fitBounds(state.manifest.bounds_lonlat,{animate:false});
              rebuildLayers();loadNetwork();
            }""")
            c['captures']['overview']=capture(page,output,c['id']+'-overview')
            q='?case='+c['directory'];status=fetch(base,'/api/regional-native/status'+q)
            network=fetch(base,'/api/water-network/status'+q)
            reaches=fetch(base,'/api/water-network/layers/reaches'+q)
            point=fetch(base,f"/api/regional-native/point{q}&lon={native['lon']}&lat={native['lat']}&snapshot=final")
            assert status['case']==network['case']==c['directory']
            assert status['manifest']['status']=='complete' and status['verification']['status']=='passed'
            assert network['coupling'] and network['coupling']['time_s']==600
            assert network['scenario_summary']['rainfall_mm_hr']==c['rate']
            assert len(reaches['features'])==2801
            c['api_checks']={'status':'passed','reaches':len(reaches['features']),
                            'face_count':c['captures']['overview']['available_faces'],'point':point}
            page.click('#native-network-view')
            page.evaluate('(b)=>{map.fitBounds(b,{animate:false});loadNetwork();loadFaces();}',bounds)
            c['captures']['network']=capture(page,output,c['id']+'-network')
            if c in (cases[0],cases[-1]):
                page.evaluate("""(p)=>{
                  document.querySelector('#native-water').checked=false;
                  document.querySelector('#network-reaches').checked=false;
                  document.querySelector('#network-nodes').checked=false;
                  document.querySelector('#network-ports').checked=false;
                  document.querySelector('#native-height').checked=true;
                  document.querySelector('#native-height-alpha').value='55';
                  map.setView([p.lat,p.lon],23,{animate:false});rebuildLayers();loadNetwork();
                }""",native)
                c['captures']['native']=capture(page,output,c['id']+'-native')
                assert c['captures']['native']['face_mode']=='native'
                assert c['captures']['native']['grid_lines']>0 and c['captures']['native']['available_faces']>0
                page.evaluate('(p)=>{map.fire("click",{latlng:L.latLng(p.lat,p.lon)});}',native)
                page.wait_for_function('(r)=>document.querySelector("#native-cell").textContent.includes("Native r"+r)',arg=native['row'],timeout=30000)
                c['api_checks']['cell_readout']=page.locator('#native-cell').inner_text()
                page.evaluate("""()=>{for(const id of ['network-reaches','network-nodes','network-ports'])document.querySelector('#'+id).checked=true;}""")
            c['load_and_capture_seconds']=round(time.monotonic()-started,2)
            audit['cases'].append({k:v for k,v in c.items() if k not in ('path','summary')})
            (output/'live_verification.json').write_text(json.dumps(audit,indent=2))
            print(f"Verified {c['rate']:g} mm/h; captures saved ({c['load_and_capture_seconds']} s)",flush=True)
        browser.close()
    audit['health_after']=fetch(base,'/healthz')
    assert not audit['javascript_errors'],audit['javascript_errors']
    assert not audit['http_failures'],audit['http_failures']
    # Leaflet and AbortController intentionally cancel obsolete requests on case/zoom changes.
    unexpected=[r for r in audit['request_failures'] if 'ERR_ABORTED' not in r['failure']]
    assert not unexpected,unexpected
    audit['status']='passed';audit['completed_utc']=datetime.now(timezone.utc).isoformat()
    (output/'live_verification.json').write_text(json.dumps(audit,indent=2))
    (output/'scenario_summaries.json').write_text(json.dumps({c['id']:c['summary'] for c in cases},indent=2))
    suite_path=ROOT/'assets/private/water_system/rainfall_suites'/suite_id
    shutil.copy2(suite_path/'comparison.csv',output/'comparison.csv')
    for kind in ('overview','network'):contact_sheet(cases,output,kind)
    pdf=write_report(cases,audit,output,base)
    (output/'README.md').write_text(
        '# Rainfall scenario visual review\n\nOpen `Rainfall_scenario_visual_review.pdf` first.\n\n'
        'All six cases were selected and inspected in the live dashboard. Compare `overview-comparison.png` '
        'for the regional depth views and `network-comparison.png` for the matched reach detail. '
        '`r0-native.png` and `r100-native.png` show the same actual 0.5 m cell window. '
        'Uncropped screenshots include the dashboard controls; `*-map.png` are map-only crops.\n\n'
        'In the live viewer, explicitly select a 10-minute rainfall case. The default is the older '
        '60-second GPU reference. Keep the saved state on final. Use 0 mm/h at 10 minutes as the control.\n\n'
        'Verification details: `live_verification.json`; source summaries: `scenario_summaries.json`; '
        'numerical comparison: `comparison.csv`. No simulation was rerun or source terrain changed. '
        'These are private survey derivatives and must stay outside Git.\n\n'
        'The active server listens on remote port 9090. There is no server on remote port 9091. '
        'A tunnel may use local port 9091 if its destination is remote port 9090; in that case browse '
        '`http://localhost:9091/regional-terrain` and test `http://localhost:9091/healthz`. '
        'In `-L 9091:127.0.0.1:9090`, the first port is local and the last is remote. '
        'If SSH lands on a different host, the forwarded target must name the model-server host.\n')
    manifest={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in output.iterdir()
              if f.is_file() and f.suffix in ('.png','.pdf','.csv')}
    (output/'artifact_sha256.json').write_text(json.dumps(manifest,indent=2))
    print(json.dumps({'status':'passed','pdf':str(pdf),'output_directory':str(output),'captures':len(list(output.glob('*.png')))},indent=2))


if __name__=='__main__':
    main()
