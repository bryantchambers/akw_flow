# Site-expert review packets

The packet builder produces illustrated, email-sized PDF volumes covering the existing physical-review queue and matching Excel response forms. It uses existing imagery, mapped geometry and saved model output. It does not run a hydraulic model or edit any model input.

## Reviewer workflow

1. Start with `Angkor_PRIORITY_first_test.pdf` and its matching response workbook. Regional volumes have their own workbook; `Review_index.tsv` locates every Review ID by PDF file and local page.
2. Each spatial item has a two-page brief: WGS84 and UTM coordinates, marked satellite photograph, survey locator, four questions, mapped reaches/storage, native terrain hillshade, saved simulated depths/face-flux directions, and terrain transects. Survey-wide stage and bathymetry questions have no invented point coordinate.
3. In the workbook, fill yellow cells in **Responses**. Click the Review ID to find its questions. **Sites** contains coordinates and PDF references; **Evidence** has one photograph/map/survey reference per row. Identify reviewer, dates, evidence basis and confidence. Set **Submit response = Ready** only on rows to return. Unknown is a valid response; leave unmeasured numeric cells blank.
4. Return the workbook and referenced supporting files. All lengths are metres; elevations require an explicit datum and measurement method. Distinguish current observations, seasonal conditions and historical interpretations.

The `Email packages` directory contains a ZIP per volume with the PDF, matching workbook and short reviewer instructions. Send the relevant volume(s), not the large combined report. The combined PDF is for local searching. All spatial locations and the two survey-wide assumption reviews are included, but this is not an exhaustive inventory of every crossing, inlet or outlet.

## Scientific interpretation

The satellite imagery and 0.5 m terrain may describe different dates. Photo acquisition dates, survey acquisition date, vertical datum/accuracy and submerged bed geometry are unconfirmed. Water or vegetation can conceal the feature of interest. A mapped contact does not prove a functioning opening. A flat/noisy water-area DTM is not a bathymetric survey.

The report explicitly labels the reference case and saved time. The current reference is a hypothetical 60-second surface-water relaxation with assumed initial levels, closed survey boundary and no observed regional inflows. It is not a calibrated historical reconstruction or a residence-time/dead-zone result. Orthogonal orange glyphs sample actual signed east/south cell-face fluxes; they are not traced streamlines. Absence of a glyph does not establish zero flow.

Review groups specify work sequence, not a measured importance score: 1 first-test controls, 2 determine relevance, 3 interpretation checks, 4 deferred for the stated scope. Items within each group are tied. Returned observations remain independent review evidence until the model team assesses them.

## Validated import

Use the durable environment (`mamba activate qmodel`). Preview is the default and does not change the review ledger:

```bash
python scripts/import_site_reviews.py returned_workbook.xlsx
```

After reviewing the listed Review IDs and validation result, apply using the revision from that preview:

```bash
python scripts/import_site_reviews.py returned_workbook.xlsx --apply --expected-revision 0
```

The importer uses the local canonical packet manifest, not user-editable spreadsheet identities. It validates packet/item IDs, original coordinates, source/context identities, enumerated choices, dates, measurements, datum/method requirements and duplicate rows. Formula cells are rejected. The complete batch is checked before any write. Revision conflicts require a fresh preview. Reimporting an identical response is idempotent; another expert's distinct response appends to the same item. Existing model-team interpretations remain unchanged. Imported responses appear in the dashboard's **Returned site-expert responses** section and are preserved when an assessment is later saved.

Source/terrain changes reject import for reconciliation. Imports append revision/history entries to the existing independent ledger; they never alter a terrain raster, network, forcing, scenario configuration or saved hydraulic result. Reviewer identity is self-reported.

## Rebuild and verification

```bash
python scripts/build_site_review_packets.py prepare --case hydraulics_gpu
python scripts/build_site_review_packets.py fetch --output PATH_PRINTED_BY_PREPARE
python scripts/build_site_review_packets.py render --output PATH_PRINTED_BY_PREPARE --workers 12
python scripts/build_site_review_packets.py polish --output PATH_PRINTED_BY_PREPARE --workers 12
python scripts/build_site_review_packets.py assemble --output PATH_PRINTED_BY_PREPARE
python scripts/build_site_review_packets.py verify --output PATH_PRINTED_BY_PREPARE
```

`fetch` caches real Esri World Imagery tiles with retrieval time, source attribution and hashes. The chosen zoom must contain real imagery: successful HTTP responses can be unavailable-map placeholders. Content checks and visual inspection are necessary. The current packet uses verified zoom-18 imagery; zoom 19 was unavailable and was excluded from final reports. No Archaeoscape parcels were localized or used as registered imagery.

The durable qmodel environment remains in Miniforge. Temporary local scratch copies of the PROJ database and immutable raster inputs avoid pathological SQLite/random reads on NFS; these are data caches, not environments, and are removed after the process exits. Rendering is bounded to 1–40 processes; each process uses one BLAS/OpenMP thread.

Verification checks one-to-one item/PDF/workbook coverage, correct coordinates and indexed pages, embedded images, spreadsheet structure, actual photo content, PDF page bounds and email file sizes. A small and geographically varied sample must also be visually inspected. `verification.json`, imagery provenance and artifact hashes accompany the output. Only a verified packet is advertised through `/api/site-review/status`; file downloads are allowlisted under `/api/site-review/files/`.
