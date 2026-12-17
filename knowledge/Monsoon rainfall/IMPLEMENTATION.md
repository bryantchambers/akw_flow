# Angkor Wat monsoon model implementation

Updated 17 December 2026. This workflow uses the verified unauthenticated preliminary run on the 2 m Angkor Wat moat grid. The field assumptions for R00001–R00003 remain provisional.

| Milestone | Work agreed | Status |
|---|---|---|
| Controlled comparison | 60 mm in 1 or 24 hours at 30% or 90% initial soil storage, followed by 72 dry hours | All four cases completed in A100 array 25141221 and passed publication checks in job 25141471. |
| Historical forcing | April through 15 November for 2004, 2013 and 2020. Event catalogue, rolling counts, catchment balances and six replay inputs | Generated and verified. Use the main dashboard's historical forcing downloads. |
| Historical replay | Wettest May–October week in 2004 and 2013, plus the 4–17 October 2020 event cluster | All six cases completed in A100 array 25141476 and passed publication checks in job 25141477. |

## Controlled comparison

The four cases share the validated preliminary grid, reference stage of 20.66024 m on the provisional datum, existing crest at B, and free-draining SW/SE outfalls. The inlet at A supplies zero external flow. A one-hour burst has intensity 60 mm/h and a 24-hour delivery has intensity 2.5 mm/h. The four initial soil states are 30 or 90 mm in a 100 mm conceptual soil store. The soil transfers water out of the modeled surface through rate-limited infiltration and drains with a 72-hour time constant. Mapped water has a separate seepage term. Potential evaporation is 4 mm per day. Groundwater redistribution and return flow are outside the current model.

## Historical forcing and estimated inlet

The replays use hourly ERA5 precipitation through Open-Meteo. The two requested footprints returned the same actual grid cell (13.50° N, 103.75° E). They share the precipitation series and still use separate detailed-area rainfall and contributing-area water balances. Hourly sampling and grid averaging limit local intensity estimates. An optional 15, 30 or 60 minute import accepts authorized precipitation reduced to both footprints, with source and description sidecars. Keep the existing CHIRPS daily and monthly series as independent rainfall context. The three replay years support scenario selection and event counts. Estimating return periods requires a longer adequately resolved record. [Open-Meteo historical data](https://open-meteo.com/en/docs/historical-weather-api), [NASA GPM IMERG](https://gpm.nasa.gov/data/imerg).

The provisional 90 m Copernicus priority-fill/D8 candidate north of A covers 0.1215 km² outside the detailed model, after excluding 0.1539 km² already represented in it. The selected cell is 379 m from A. That candidate supplies an exploratory hydrograph through a lumped soil store and fast and slow runoff reservoirs. Canal connectivity between the candidate pour point and A, capture from Phnom Kulen, and actual inlet discharge remain unverified. A separate seasonal storage estimate using fixed moat hypsometry supplies the initial stage for each replay. Forward flow through the outfalls is reduced by the prescribed tailwater sensitivity. The current one-way controls do not simulate backflow into the model domain.

| Baseline | Window in Cambodia local time | ERA5 May–October rain (mm) | Window rain (mm) | Rain in next 72 h (mm) | Peak estimated A (m³/s) |
|---|---|---:|---:|---:|---:|
| 2004 | 2–8 May | 944.6 | 137.8 | 7.2 | 0.121 |
| 2013 | 11–17 June | 1,336.8 | 175.8 | 15.7 | 0.089 |
| 2020 | 4–17 October | 1,030.5 | 228.5 | 6.1 | 0.017 |

The October cases vary A to 0.5× and 2× and separately set each downstream level 0.15 m above the local low outlet cell. They preserve the same rain and start state. All historical cases retain recorded forcing in the 72 hours after the selected window. The catalogue contains 1,758 rows across both footprints and all 3, 6 and 12 hour dry-gap settings. The rolling table contains 9,072 window rows for 7, 14 and 30 day counts, including counts ≥15, ≥30 and ≥60 mm in one hour. Repeated rows across dry-gap settings and footprints describe different catalogues.

## Outputs and verification

Open [Monsoon scenarios](http://127.0.0.1:9090/#monsoon) on the main dashboard. The rainfall event catalogue, rolling counts, seasonal water balance, and contributing-area GeoTIFF are available before GPU computation. The main dashboard reads only hydraulics suites with completed verification. Each suite publishes hydrographs, ponding and water-loss maps, an animation, case budgets, forcing, and GeoTIFFs. The suite compares water still tagged from the event-end moat with the separately tagged pulse at A. Wet duration counts time above 1 cm. An unreached 50% moat tag turnover remains right-censored at the end of observation.

Use the same elapsed time after the rain ends when comparing remaining pooled area. The historical plots align on the end of each selected wet window and include later rain. The controlled dry and wet starts produced identical infiltration, outlet discharge, and ponding for each duration. Neither initial state reached the soil storage limit under 1 mm/h maximum land infiltration and the configured drainage. The solver uses the same infiltration capacity for both moisture states. Surface crusting and compaction would require a separate infiltration assumption.

Forcing packages and the solver working directories are under `assets/private/water_system`. Run policies and fixed inputs are in `configs/monsoon_scenarios.json`. Published derivatives are in `knowledge/Monsoon rainfall/results` and excluded from Git. The pipeline uses `scripts/build_monsoon_history.py`, `scripts/run_monsoon_suite.py`, the A100 `scripts/slurm/monsoon.sbatch`, and the CPU `scripts/slurm/monsoon_publish.sbatch`. Each suite preserves forcing, source hashes and assumptions. GPU cases use the durable qmodel A100 environment, a two-case array limit and restartable 24-hour checkpoints. Verification requires nonnegative, finite diagnostics, tag depth no greater than water depth, and closed surface, soil and tagged-water budgets.

The forcing checks and CUDA-simulator restart check passed. The browser check on port 9090 verified run status, historical download bytes, route access, and mobile layout. The main dashboard now lists both verified suites. Priority field inputs are surveyed bed and crest elevations, inlet stage and discharge at A, water levels at the SW and SE receivers, and gauges or calibrated half-hourly rainfall. The replays apply modern forcing to provisional geometry and support hydraulic screening.

A synthetic suite passed publication checks for budgets, a hydrograph, maps, GIS bands and a 31-frame animation.

See [the rainfall evidence and sources](README.md) for seasonal context, monthly totals and design intensities.
