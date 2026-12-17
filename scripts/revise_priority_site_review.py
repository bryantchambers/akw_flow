#!/usr/bin/env python3
"""Refresh the first-test PDF and Excel package from an issued packet and saved pulse run."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import zipfile

from build_site_review_packets import (
    PAGE, PACKETS, ROOT, SERVICE, TO_GEO, TO_XY, ZOOM, axes, build_workbook,
    cache_satellite_tile, draw_geometries, footer, header, image, load_worker,
    item_pages, paragraph, satellite_image, save_fig, tile_range, write,
)
from matplotlib.colors import LightSource
import matplotlib.pyplot as plt
import numpy as np
from openpyxl import load_workbook
import pymupdf
from reportlab.pdfgen import canvas

PDF = 'Angkor_PRIORITY_first_test.pdf'
XLSX = 'Angkor_PRIORITY_first_test_responses.xlsx'
ZIP = 'Angkor_PRIORITY_first_test.zip'
EMAIL = 'EMAIL_DRAFT.txt'
CROP = '#f6bc52'
SECTION = '#cc1258'
QUESTION_SET = 'priority-quick-confirmation-v1'
QUICK_REVIEW = {
    'R00001': [
        ('What is at the dry break?', 'Dam/weir, bridge, culvert, embankment, other, or unknown.'),
        ('How does water pass it?', 'Under/through, over, both, neither, or unknown. If seasonal, a phrase like “over in floods only” is enough.'),
    ],
    'R00002': [
        ('Do you have canal bed elevations at A, B and the inlet to the moat?',
         'Give values in metres and the vertical datum, or point us to a survey. Mark the inlet if you know it.'),
        ("Across C–C', do you have exposed bed elevations or dry-season water depths?",
         'Give a few values along the line or a survey reference. For depths, add the water-surface elevation from the same visit if available.'),
    ],
    'R00003': [
        ('Does the canal at A feed the moat?',
         'Yes, no, seasonally, or unknown. If yes, point to where it enters the moat.'),
        ('Is there a water connection south of E?',
         'Outflow, inflow, both, no connection, or unknown. If there is a connection, point to it on the map and give the season if known.'),
    ],
}
EMAIL_DRAFT = """Subject: Angkor waterway review | three quick checks

Hello,

Could you help us check three details about the canal and its connection to
the moat? The attached PDF shows the locations. A short reply or a mark on
the map is enough, and “unknown” is fine. If time is short, the first and
third items are the most useful to confirm together.

1. R00001 (page 2). What is at the dry break: a dam or weir, bridge,
   culvert, embankment, or something else? Does water pass under or through
   it, over it, both, or neither?
2. R00002 (page 4). Do you have canal bed elevations at A, B and the
   inlet to the moat? Across C to C′, do you have exposed bed elevations
   or dry-season water depths? A survey reference is enough. If you send
   elevations, please include the vertical datum if known. For water
   depths, the water level at the time is helpful if it was recorded.
3. R00003 (page 6). Does the canal at A feed the moat? Is there an inflow
   or outflow south of E? Please point to the inlet or outlet on the map
   and mention the season if relevant.

A reply to this email is fine. If you prefer the workbook, use Answer 1
and Answer 2 in the matching row and mark that row Ready. A photo or survey
reference is welcome if you already have one.

Thank you.
"""
REVIEWER_NOTE = """ANGKOR QUICK REVIEW

Open the PDF at page 2 (dry break), 4 (bed elevations and depths), or
6 (flow into and out of the moat). The next page gives supporting maps
and context for each item.

Reply by email with a short answer, a marked map, or a survey reference.
If you prefer the workbook, use Answer 1 and Answer 2 in the matching
row, add your reviewer details, and mark the row Ready. Unknown is fine.
For bed elevations give metres and the vertical datum wherever known.
For water depths give a location and date, and include same-day water
level if available.
"""


def render_maps(manifest, output, pulse, cells, scratch):
    """Use actual model bounds and face masks, plus a proposed survey cross section."""
    x0, y0, x1, y1 = pulse['bounds_utm_m']
    rows, cols = pulse['shape']
    spacing = pulse['solver_spacing_m']

    def xy(indices):
        r, c = np.divmod(indices, cols)
        return x0 + (c + .5) * spacing, y1 - (r + .5) * spacing

    saddle = TO_XY.transform(*manifest['items'][0]['geometry']['coordinates'])
    segments = {}
    points = {}
    for letter, edge in [('A', 'north'), ('D', 'east'), ('E', 'south')]:
        xx, yy = xy(cells[edge])
        # Include the exterior cell faces that the stage masks intersect.
        if edge == 'north':
            yy[:] = y1
        elif edge == 'east':
            xx[:] = x1
        else:
            yy[:] = y0
        segments[letter] = xx, yy
        mid = len(xx) // 2
        points[letter] = float(xx[mid]), float(yy[mid])
    points['B'] = saddle

    column = round(.82 * cols)
    moat_rows = np.flatnonzero(cells['labels'][:, column] == 1)
    if not moat_rows.size or moat_rows[-1] - moat_rows[0] + 1 != moat_rows.size:
        raise ValueError('Selected section must cross one continuous mapped moat segment')
    start = max(0, moat_rows[0] - round(35 / spacing))
    stop = min(rows, moat_rows[-1] + round(35 / spacing) + 1)
    profile_x, profile_y = xy(np.arange(start, stop) * cols + column)
    points['C'] = (float(profile_x[0]), float(profile_y[0]))
    points["C'"] = (float(profile_x[-1]), float(profile_y[-1]))
    centre = xy(moat_rows[len(moat_rows) // 2] * cols + column)
    points['M'] = tuple(map(float, centre))

    bounds = (x0-55, y0-55, x1+55, y1+55)
    tx0, ty0, tx1, ty1 = tile_range(bounds)
    tiles = [(x, y) for x in range(tx0, tx1+1) for y in range(ty0, ty1+1)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        provenance = list(pool.map(cache_satellite_tile, tiles))
    write(scratch/'priority_imagery_provenance.json', {
        'service': SERVICE, 'zoom': ZOOM, 'assembled_utc': datetime.now(timezone.utc).isoformat(),
        'photo_acquisition_date': 'Unknown', 'tiles': provenance,
    })
    satellite = satellite_image(bounds, 1250, 1250)
    z = cells['terrain']
    shade = LightSource(315, 45).hillshade(
        np.where(np.isfinite(z), z, np.nanmedian(z)), dx=spacing, dy=spacing)
    load_worker(output/'manifest.json')
    extent = (x0, x1, y0, y1)
    for kind in ('bed', 'stage'):
        for background in ('satellite', 'terrain'):
            fig, ax = axes(bounds, (6.2, 6.2))
            if background == 'satellite':
                ax.imshow(satellite, extent=(bounds[0], bounds[2], bounds[1], bounds[3]))
            else:
                ax.imshow(np.where(np.isfinite(z), shade, np.nan), extent=extent,
                          cmap='gray', vmin=0, vmax=1)
                draw_geometries(ax, pulse['bounds_utm_m'])
            ax.plot([x0,x1,x1,x0,x0], [y0,y0,y1,y1,y0], '--', color=CROP,
                    linewidth=1.5, zorder=10)
            labels = ('A', 'B', 'C', "C'") if kind == 'bed' else ('A', 'B', 'M', 'D', 'E')
            if kind == 'bed':
                ax.plot(profile_x, profile_y, color='white', linewidth=4, zorder=11)
                ax.plot(profile_x, profile_y, color=SECTION, linewidth=2, zorder=12)
            else:
                for xx, yy in segments.values():
                    ax.scatter(xx, yy, color='#ff942e', s=6, zorder=12, linewidths=0)
            for letter in labels:
                x, y = points[letter]
                ax.scatter(x, y, color=SECTION, edgecolor='white', s=42, linewidth=1.2, zorder=14)
                offset = (-13, 9) if letter == 'D' else (11, 6)
                ax.annotate(letter, (x, y), xytext=offset, textcoords='offset points',
                            fontsize=10, weight='bold', color='#203b35', ha='center',
                            bbox={'facecolor':'white','edgecolor':'none','pad':2}, zorder=15)
            save_fig(fig, scratch/f'{kind}_{background}.jpg')

    fig, ax = plt.subplots(figsize=(5.0, 2.45), dpi=160, layout='constrained')
    distances = np.arange(stop-start) * spacing
    ax.axvspan((moat_rows[0]-start)*spacing, (moat_rows[-1]-start)*spacing,
               color='#c9e6f4', label='Mapped moat footprint')
    ax.plot(distances, z[start:stop, column], color='#203b35', label='LiDAR terrain samples')
    ax.set(xlabel="Distance from C toward C' (m)", ylabel='Terrain elevation (m)')
    ax.tick_params(labelsize=8)
    ax.legend(loc='best', fontsize=8)
    ax.grid(alpha=.22)
    save_fig(fig, scratch/'moat_section.jpg')
    return points


def field_pages(pdf, manifest, points, pulse, scratch):
    w, h = PAGE
    x_text = 432
    width = w - x_text - 28
    labels = {'A':'North canal at model edge', 'B':'Dry break from R00001',
              'C':'Proposed section, north end', "C'":'Proposed section, south end',
              'M':'Moat observation reference', 'D':'East model edge', 'E':'South model edge'}
    kind_info = [
        ('bed', 'R00002', 'Canal bed and moat depth', ('A','B','C',"C'")),
        ('stage', 'R00003', 'Flow into and out of the moat', ('A','B','M','D','E')),
    ]
    for offset, (kind, rid, title, markers) in enumerate(kind_info):
        header(pdf, f'{rid} | {title}', 'First-test controls | Northern canal and moat segment')
        paragraph(pdf, 'SATELLITE | 750 m view', 28, h-112, 385, 10)
        image(pdf, scratch/f'{kind}_satellite.jpg', 28, 102, 380, 367)
        caption = ("Dashed amber: test crop. Pink: suggested section C to C'." if kind == 'bed' else
                   'Dashed amber: test crop. Solid orange: stage boundaries in the saved run.')
        p_y = paragraph(pdf, caption, 28, 95, 380, 8)
        paragraph(pdf, 'Esri, Vantor, Earthstar Geographics and the GIS User Community. Photo date unknown.', 28, p_y-4, 380, 8)
        y = paragraph(pdf, 'QUICK CONFIRMATION', x_text, h-112, width, 11)-14
        for n, (prompt, hint) in enumerate(QUICK_REVIEW[rid], 1):
            y = paragraph(pdf, f'{n}. {prompt}', x_text, y, width, 12)-5
            y = paragraph(pdf, hint, x_text, y, width, 10)-15
        y -= 4
        y = paragraph(pdf, 'MAP REFERENCES | WGS84 latitude, longitude', x_text, y, width, 9)-7
        for letter in markers:
            lon, lat = TO_GEO.transform(*points[letter])
            y = paragraph(pdf, f'{letter}  {labels[letter]}   {lat:.6f} N, {lon:.6f} E',
                          x_text, y, width, 8.5)-3
        paragraph(pdf, f'Use Answer 1 and Answer 2 in Excel row {rid}, or reply by email. A marked map or Unknown is fine.', 28, 42, w-56, 9)
        footer(pdf, manifest, 4+offset*2)
        pdf.showPage()

        header(pdf, f'{rid} | Field evidence and model context',
               'First-test controls | Match map letters to the preceding page')
        paragraph(pdf, '0.5 m TERRAIN AND MAPPED WATER FEATURES', 28, h-83, 390, 10)
        image(pdf, scratch/f'{kind}_terrain.jpg', 28, 120, 380, 376)
        paragraph(pdf, 'LiDAR hillshade. Teal shows mapped reaches and blue outlines mapped storage. The dashed amber line is the model crop.', 28, 107, 380, 9)
        if kind == 'bed':
            paragraph(pdf, "TERRAIN PROFILE | C TO C'", x_text, h-83, width, 10)
            image(pdf, scratch/'moat_section.jpg', x_text, 301, width, 200)
            notes = [
                'The blue band marks the mapped moat footprint. The dark line samples the terrain raster. The submerged bed and terrain elevation datum still need confirmation.',
                "At A/B, look for a bed or invert survey across the channel and any opening. For C to C', look for soundings or a surveyed cross section extending from bank to bank.",
                'For each record, give its date, coverage, units, datum or benchmark and measurement method. If you have water depth alone, include the water level at the time if recorded. Identify any reaches where a plausible depth range is the only evidence.',
            ]
            y = 294
        else:
            notes = [
                'A | North canal. Trace the upstream supply beyond the crop. Record the source, operable structures, any observed flow, and dated dry- and wet-season water levels.',
                'B and M | Check passage at the dry break and whether it reaches the moat. Identify a practical water-level observation location and the receiving level when passage occurs.',
                'D and E | These are artificial edges through the cropped moat. Locate any real structures or water routes farther along the moat. Give their coordinates, condition and operating season if known.',
                f"Saved test inputs | North base {pulse['north_stage_m']:.2f} m with a +0.15 m pulse. East and south edges held at {pulse['outlet_stage_m']:.2f} m. These are imposed levels on a provisional datum. Field evidence should establish initial water levels, inlet supply and the receiving level separately.",
            ]
            y = paragraph(pdf, 'WHAT TO CHECK ALONG THE ROUTE', x_text, h-83, width, 10)-12
        for note in notes:
            y = paragraph(pdf, note, x_text, y, width, 11)-13
        paragraph(pdf, 'Record the observation location, date or season, measurement method, and source. Mark unknowns in the workbook.', 28, 43, w-56, 9)
        footer(pdf, manifest, 5+offset*2)
        pdf.showPage()


def revise(output, pulse_dir):
    output = output.resolve()
    manifest = json.loads((output/'manifest.json').read_text())
    pulse = json.loads((pulse_dir/'manifest.json').read_text())
    expected = ['R00001', 'R00002', 'R00003']
    items = manifest['items'][:3]
    if [c['review_id'] for c in items] != expected or [c['candidate_type'] for c in items[1:]] != ['bathymetry_assumption','stage_assumption']:
        raise ValueError('Unexpected priority packet order')
    revised_questions = {rid: [f'{prompt} {hint}' for prompt, hint in prompts]
                         for rid, prompts in QUICK_REVIEW.items()}
    question_sets = manifest.setdefault('question_sets', {})
    if question_sets.setdefault(QUESTION_SET, revised_questions) != revised_questions:
        raise ValueError('Question text changed under an existing version')
    qa = output/'_quality_checks'
    qa.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output, prefix='.priority-revision-') as name:
        work = Path(name)
        with np.load(pulse_dir/'domain.npz') as cells:
            points = render_maps(manifest, output, pulse, cells, work)
        saddle_pages = canvas.Canvas(str(work/'saddle.pdf'), pagesize=PAGE, pageCompression=1)
        item_pages(saddle_pages, manifest, items[0], 2, quick_review=QUICK_REVIEW['R00001'])
        saddle_pages.save()
        pages = canvas.Canvas(str(work/'assumptions.pdf'), pagesize=PAGE, pageCompression=1)
        field_pages(pages, manifest, points, pulse, work)
        pages.save()
        with (pymupdf.open(output/PDF) as old,
              pymupdf.open(work/'saddle.pdf') as saddle,
              pymupdf.open(work/'assumptions.pdf') as additions,
              pymupdf.open() as revised):
            toc = old.get_toc()
            revised.insert_pdf(old, from_page=0, to_page=0)
            revised.insert_pdf(saddle, from_page=0, to_page=0)
            revised.insert_pdf(old, from_page=2, to_page=2)
            revised.insert_pdf(additions)
            revised.set_toc(toc)
            revised.set_metadata(old.metadata)
            for idx in (0, 2):
                assert old[idx].get_pixmap().samples == revised[idx].get_pixmap().samples
            for idx, rid in enumerate(['R00001', 'R00001', 'R00002', 'R00002', 'R00003', 'R00003'], 1):
                page = revised[idx]
                assert rid in page.get_text()
                assert all(page.rect.contains(pymupdf.Rect(block[:4])) for block in page.get_text('blocks'))
                page.get_pixmap(matrix=pymupdf.Matrix(1.45,1.45)).save(qa/f'revised_priority_page_{idx+1}.png')
            revised.save(work/PDF, garbage=3, deflate=True)
        build_workbook(manifest, items, work/XLSX, question_set=QUESTION_SET)
        book = load_workbook(work/XLSX)
        assert [row[0].value for row in book['Responses'].iter_rows(min_row=2)] == expected
        assert all(cell.hyperlink.location and cell.hyperlink.target is None
                   for cell in book['Responses']['A'][1:])
        assert all(not sheet.tables for sheet in book)
        with zipfile.ZipFile(work/XLSX) as workbook:
            assert workbook.testzip() is None
        (work/EMAIL).write_text(EMAIL_DRAFT, encoding='utf-8')
        with zipfile.ZipFile(work/ZIP, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name in (PDF, XLSX):
                archive.write(work/name, name)
            archive.writestr('READ_ME_FIRST.txt', REVIEWER_NOTE)
        with zipfile.ZipFile(work/ZIP) as archive:
            assert archive.testzip() is None
            assert all(archive.read(name) == (work/name).read_bytes() for name in (PDF, XLSX))
        assert (work/ZIP).stat().st_size < 12_000_000
        for name in (PDF, XLSX, ZIP, EMAIL):
            target = output/('Email packages' if name == ZIP else '')/name
            (work/name).replace(target)
        (work/'priority_imagery_provenance.json').replace(output/'priority_imagery_provenance.json')

    for volume in manifest['volumes']:
        if volume['file'] == PDF:
            volume['bytes'] = (output/PDF).stat().st_size
    write(output/'manifest.json', manifest)
    write(PACKETS/manifest['packet_id']/'manifest.json', manifest)
    hashes = json.loads((output/'artifact_sha256.json').read_text())
    for name in (PDF, XLSX, EMAIL):
        hashes[name] = hashlib.sha256((output/name).read_bytes()).hexdigest()
    write(output/'artifact_sha256.json', hashes)
    print(output/'Email packages'/ZIP)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packet', type=Path)
    parser.add_argument('pulse_run', type=Path)
    args = parser.parse_args()
    revise(args.packet, args.pulse_run)
