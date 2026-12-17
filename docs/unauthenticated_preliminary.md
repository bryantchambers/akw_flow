# Unauthenticated preliminary run

The first screen solves surface flow for the Angkor Wat moat and neighboring channels. A, B and the two downstream edges refer to the priority site review. The calculation uses both mapped moat polygons and a 2 m grid derived from the supplied 0.5 m terrain. The area extends south of E, with space outside the moat banks for overflow and drainage to develop.

- **R00001.** At B, preserve terrain highs around the interpreted earthen footpath or levee. Use the pulse audit saddle as a provisional minimum spill crest across the intersecting mapped canal cells. Flow can overtop the crest when water level exceeds it. Other potential paths use the terrain surface.
- **R00002.** Use terrain as the bed baseline. A provisional common starting moat level is 0.25 m above its terrain 25th percentile. The terrain in submerged areas, vertical datum and initial stage need field evidence.
- **R00003.** Supply the mapped canal at A with an assumed triangular inflow. Preserve the moat levees and resolve overland paths across them. Two free-draining model outlets are on exterior cells in the apron beyond the south side. Where a mapped channel crosses the exterior, choose a local low section with evidence from the saved 60 mm/h run when available. The run manifest records the support for each boundary and its UTM position.

| Scenario | Rain for 1 hour | Peak inflow at A |
|---|---:|---:|
| Low | 15 mm/h | 0.10 m³/s |
| Medium | 30 mm/h | 0.30 m³/s |
| High | 60 mm/h | 0.60 m³/s |

Rain and inlet flow stop after one hour. Follow the recession for 23 additional hours. The scenarios compare combined rain and upstream flood forcing. An observed activation threshold would require holding inflow fixed and bracketing the rain intensity in further cases.

The model tags water entering A from minute 20 through minute 30. The tag is an inert water fraction advected with the flow. Tag leaves with that water through drainage, infiltration and evaporation. The animation shows this water pulse and time-varying depth. Remaining tag and time to remove half the tagged input describe turnover of this modeled pulse across the domain. Spatial exposure integrates local tagged fraction over time. Times beyond the simulated window are censored.

Evaporation is a uniform **4 mm/day** potential rate and depends on wetting duration for the realized loss. Apply an effective land infiltration rate of **1.0 mm/h** and mapped-water seepage of **0.1 mm/h** where there is water available. These are adjustable assumptions. Seepage reports surface water transferred into the ground. It gives no aquifer destination, rise in groundwater level or return flow. The surface balance accounts separately for these losses, outfalls and final storage.

The screen flags final pools 1–30 cm deep that were wet after the storm for at least 6 h and accumulated at least 6 h of shallow, low-speed conditions under a 1 cm/s face-speed threshold. This identifies places to inspect. Regional bathymetry, field stage and soil measurements are needed to judge whether pools of this size and duration really persist. Algal growth would also depend on nutrients, light and temperature. See the [EPA lake restoration manual](https://nepis.epa.gov/Exe/ZyPURL.cgi?Dockey=00001K2S.TXT) for the role of flushing and the [EPA nutrient factsheet](https://www.epa.gov/system/files/documents/2021-07/parameter-factsheet_nutrients.pdf) for nutrients and blooms.

Run from the repo root with the durable qmodel environment and the allocated A100 environment:

```bash
python scripts/run_unauthenticated_preliminary.py prepare
sbatch --array=0-2%2 scripts/slurm/unauthenticated_preliminary.sbatch RUN_DIRECTORY
python scripts/visualize_unauthenticated_preliminary.py RUN_DIRECTORY OUTPUT_DIRECTORY
```

The prepared run contains the exact terrain and control masks, input assumptions, source code fingerprints and model coordinate references. View the GIF for the pulse and ponding and use the GeoTIFFs to compare depth, persistence and losses with local maps in GIS.
