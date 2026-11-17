# Physical boundary review

Open **Regional flow & rainfall** at `/regional-terrain` and scroll to **Physical boundary review**. This panel shares the active native map and rainfall/snapshot selectors. It records independent annotations; it does not alter terrain, model configuration, a hydraulic network or saved output, and never launches a model.

1. Choose **Locate audited pulse saddle**. The map locates the known dry belt. Its source note explicitly refers to the separate `pulse_20261116T111650` crop; the point/face evidence below belongs to the selected regional case and saved state. Crop row/column indices are not regional indices.
2. Choose **Draw transect**, click two or more map positions across a bank/contact, then **Finish transect**. The line samples the selected case's native terrain, with actual spacing, valid fraction and unbridged NoData/outside gaps. Move the pointer across the plot to inspect stations. Length is limited to 0.5–2,000 m, with 2–100 vertices and at most 4,096 samples. Direction is arbitrary and elevations/datum are provisional; the terrain surface is not surveyed channel bed.
3. Inspect the existing terrain, mapped water/bank, reach/node/contact layers and the panel's signed east/south face discharge, case, state and simulation time. These do not establish a throughflow path or prove a structure exists. **Inspect current case** explicitly refreshes stale evidence. Changing case/state clears displayed profile/flow evidence and disables saving until evidence is inspected again.
4. Record a self-reported reviewer, interpretation, evidence description and concrete reference, uncertainty and next action. **Unresolved** requires a next action; **Reviewed hypothesis** requires interpretation, evidence/reference and uncertainty; **Observation claim** requires observation text and a concrete evidence reference. These labels express reviewer claims, not automated scientific acceptance. Select **Save independent review**.
5. **Add candidate** creates a point on the next map click for crossings, banks, contacts, outlets and outer/NoData boundaries. Stage/boundary and bathymetry/datum assumptions create separate non-spatial records immediately. New candidates become durable on save. The queue combines the current viewport (maximum 500 spatial items), a pinned curated audit priority, saved candidates and independent assumptions. If truncated, zoom closer. It is not an exhaustive regional inventory.
6. **Reload ledger / queue** refreshes the global revision and preserves an unsaved form. Another tab's save produces a 409 conflict; review its changes before saving the retained form again. Reloading the page restores saved candidates and decisions. **Download ranked review list · TSV** downloads a flat, spreadsheet-friendly worklist, including unreviewed items. The technical backup retains the full JSON decision history.

## Start with the controls for one model route

An exploratory hydraulic model already exists. Reviewing every crossing in the region is not a prerequisite for the next bounded test. Choose the inlet, receiving outlet and relevant channel/storage extent; then define the controls and assumptions that could change that route. Do not lower an uncertain ridge just to obtain flow. Explicit alternative bed and stage scenarios can support exploratory runs while measurements remain unavailable.

The queue and TSV use this work order, which is a planning judgement rather than a computed hydraulic importance score:

| Work group | Review phase | When needed |
| --- | --- | --- |
| 1 | First-test controls | Resolve the chosen inlet, outlet, controlling barriers, initial stages and explicit bed/datum assumptions before its throughflow test. |
| 2 | Triage: determine relevance | Establish whether an unclassified contact or crossing affects that route or exchanging storage. |
| 3 | Interpretation checks | Review storage volumes, side exchange and branch splits before interpreting retention and contaminant hotspots. |
| 4 | Deferred | Outside the stated initial scope, with reviewer rationale; revisit for expanded domains or flood scenarios. |

Sort **Work group ascending: 1, 2, 3, 4**. Triage is group 2. Items within the same group are tied; alphabetical ordering is for display only, not an inferred ranking of physical importance. The separate **Needed before first test** column is Yes for group 1, Unknown for group 2 and No for groups 3/4. No here refers only to the initial bounded exploratory test, not to later scientific validation.

The pulse-crop dry barrier and stage/bathymetry prompts have suggested group 1. Other contacts start in group 2 until relevance is reviewed. An on-route classification suggests group 1; exchanging side storage suggests group 3. These are reviewer claims, not automated path analysis. Completing a reviewer status or assigning a lower work group does not certify model readiness.

Select a candidate, set **Relation to chosen route**, **Study scope / route**, and **Priority / route rationale**. Leave **Use suggested work order** to use these defaults, or assign a priority explicitly. Save through the existing review form. Filter the queue by priority or status.

The main TSV has **one row per item** with separate sortable columns. Channel ID, Storage ID, Reach ID, contact length, terrain sample, coordinates and status each have their own column. Priority reasons, next actions and interpretations remain separate text fields. Candidate context is no longer used as a fallback next action. No evidence lists or export metadata are packed into item cells.

Downloads:

- **Review list · TSV**: the main item table only, with numeric Work group and coordinates.
- **Review workbook · Excel**: five separate sheets: Review items, Evidence, Sources, Notes, Metadata. Tables have column filters, frozen headers, typed numeric cells and no merged cells. Evidence and source references have one row per entry linked by Item ID.
- **All tables · TSV ZIP**: the same five tables as individual tab-delimited files. Metadata appears once, as property/value rows.
- **Technical backup · JSON history**: complete saved before/after history for audit and recovery.

Coverage includes all curated prompts, all saved items, and contacts from the chosen extent: the entire supplied survey (maximum 20,000 mapped contacts) or the current viewport (maximum 500). It is not an exhaustive inventory of every crossing, inlet or outlet. Metadata reports extent and truncation. Export ignores display filters. Selected export case is metadata; the original reviewed case/snapshot stays attached to each saved decision.

Open the TSV using UTF-8 with a tab delimiter. Free-text tabs and line breaks are flattened, and formula-leading text is escaped. The Excel workbook avoids delimiter-import ambiguity and stores text explicitly. Spreadsheet edits are offline working notes: import is not implemented. Save final decisions through the dashboard to retain revision checks and history.

Private records reside in `assets/private/physical_boundary_review/reviews.json`, separately from the legacy channel-review ledger. Saves use a process/file lock, expected global revision, restrictive permissions, fsync and atomic replace. There is no deletion in this MVP. Large terrain identities are file size/mtime, not content hashes; small manifests, catalog, audit references and mapped-port sources use SHA-256. Candidate identities/geometry/source snapshots are immutable. If a seed or source changes/disappears, the old record and history remain inspectable/exportable and are marked stale; changed identity cannot overwrite that record. A separate manual candidate may document a newly inspected source. Mapped source provenance remains distinct from the case selected for flow evidence.

The service follows existing local-dashboard deployment and same-origin write rules. Reviewer names are self-reported, with no authentication. Evidence reference text is stored as text; it does not open arbitrary paths. Profile/case resolution is allowlisted. No data or run is scientifically validated by completing this workflow.

## Verification checkpoint, 17 November 2026

**39 automated tests passed** across the focused backend and existing dashboard/case/face/view suites, and **22 browser checks passed** with no JavaScript runtime errors. Test output is recorded in `knowledge/Fixed-terrain model/Physical boundary review/tests.log`. Browser checks and screenshots are in that directory. The live `:9090` interface was exercised; persistence-only requests used an isolated HTTP fixture with the identical dashboard Handler and actual case sources, to leave production records untouched. Synthetic fixture annotations and export are clearly labelled verification artifacts. Browser acceptance includes native profile drawing, selected-case signed evidence, separate assumptions/manual crossing, save/reload, two-tab conflict retention, export provenance, stale-evidence clearing, integrated 3D tabs and 390-pixel mobile controls. No new hydraulic run was performed.

Remaining scientific gates are independent terrain/datum/bathymetry documentation, site/structure observations, boundary/stage evidence, and calibration/validation suitable for the intended question. Region-wide candidate inference and directed wet-path calculations remain deferred as described in the implementation plan.

## Ranked TSV verification, 17 November 2026

The TSV/work-order extension passed 25 focused review and HTTP tests and 12 browser checks. Live HTTP verified the TSV content type and attachment filename. The browser downloaded a real ranked list containing unreviewed contacts, tested priority filtering and independent export scope, checked desktop/mobile controls and confirmed no JavaScript errors or production ledger changes. Evidence and an example TSV are in `knowledge/Fixed-terrain model/Physical boundary review/TSV worklist/`. No TSV import or automatic hydraulic ranking is implemented.

## Export structure correction, 17 November 2026

Replaced compound list cells and repeated metadata with normalized item/evidence/source/note/metadata tables. Work groups are explicitly numeric 1–4, with triage at 2 and no invented ranking within groups. Verification includes typed cells, no merged cells, independent source/evidence rows, TSV/Excel/ZIP consistency, browser downloads, desktop/mobile controls and unchanged production records. Fresh files and checks are in `knowledge/Fixed-terrain model/Physical boundary review/Spreadsheet exports/`.
