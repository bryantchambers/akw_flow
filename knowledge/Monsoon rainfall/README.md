# Rainfall forcing for the Angkor Wat model

The [implementation and run record](IMPLEMENTATION.md) tracks the approved controlled comparison, estimated historical forcing, Slurm jobs, and verified dashboard outputs.

The 15, 30 and 60 mm/h preliminary runs represent one-hour bursts of 15, 30 and 60 mm. Each starts from the same assumed water state, applies a different inlet flood peak at A, and ends after 23 h of recession. They show how the current geometry handles a short forcing pulse. A seasonal model also needs the spacing of storms, carryover between events, delayed catchment inflow and changing downstream levels.

## What the rainfall records show

CHIRPS v2 monthly estimates at 13.425° N, 103.875° E give a May–October median of 1,235 mm and a 90th percentile of about 1,372 mm for 1991–2020. In the 1991–2024 series the two wettest seasons were 2013 (1,659 mm) and 2022 (1,625 mm). October 2020 had 452 mm against an October median of 224 mm. Its May–October total was 1,419 mm. Monthly totals and their ranks describe the rainfall grid cell at Angkor Wat, which covers roughly 5 km. They do not measure rainfall intensity at the temple or at an upstream gauge.

The NOAA daily CHIRPS response for the same coordinates contained only nine complete years from 1992 through 2024. The table below describes the available years. It is not a continuous daily climatology. Wet days use a threshold of 1 mm, and the 20 mm thresholds are daily accumulations.

| Period | Wet days | Days with at least 20 mm | Total or context |
|---|---:|---:|---|
| September, median of nine sampled years | 21 in 30 days | 4 in 30 days | A late-monsoon month |
| May–October, median of nine sampled years | 118 in 184 days | 13 in 184 days | A full wet season |
| October 1–21, 2020 | 18 in 21 days | 10 in 21 days | 361 mm |
| October 4–17, 2020 | See daily CSV | See daily CSV | 295 mm in 14 days |

Siem Reap provincial rainfall documentation identifies May–October as the wet season and notes the role of upstream rain from Phnom Kulen in city flooding. The September 2011 flash-flood case includes a reported 24-hour observation of about 200 mm in the Banteay Srei record. The October 2020 regional sequence included a monsoon trough and rainfall associated with Tropical Storm Linfa. The CHIRPS and ERA5 curves differ because they represent different products, grid locations and day boundaries. Neither a daily grid nor a storm track supplies a local hourly rain gauge series.

Published Siem Reap design estimates put the two-year one-hour depth near 55 mm and the three-year depth near 65 mm in one provincial curve. That places 60 mm in an hour in the range of a strong short storm. The road guidance places the ten-year one-hour depth near 90 mm. Depending on the two references, ten-year 24-hour depths are about 144–166 mm. Compare depths at the same duration, and keep annual design exceedance probabilities separate from counts of storms during a specific month.

## How to build the rainfall and inflow series

1. Combine gauge records with half-hourly GPM IMERG Final Run for the temple and upstream catchment. Use daily CHIRPS for seasonal totals and multi-day accumulation checks. Use NOAA IBTrACS to identify candidate cyclone-related dates and verify the actual rainfall and river response.
2. Count events using a stated separation rule, such as six consecutive hours without measurable rain. Check whether results change with three and twelve hours. Save each event’s depth, duration, maximum 30-minute and one-hour rate, gap from the previous event, and antecedent 7-, 14- and 30-day rainfall. Report counts within calendar months or fixed windows. Estimate annual extreme frequency separately from event counts.
3. Run a low-cost water balance and catchment-routing model continuously through the season. Carry soil wetness, groundwater or an effective drainage state, and moat stage through event gaps. Route upstream rain over the contributing catchment to obtain a time-dependent inlet hydrograph at A. Use levels from hydraulically connected downstream reaches as tailwater, with sensitivity cases when levels are uncertain.
4. Send representative windows to the detailed model with their initial water and soil states. Test a slow wet spell, an isolated sub-hourly cloudburst, clustered storms before drainage is complete, and a multi-day cyclone or monsoon-trough sequence. Use both a typical and very wet season to generate those starting states. Keep the terrain fixed across tests.
5. For a first controlled test, compare the same 60 mm total over 1 h and 24 h. Repeat both after 7–14 wet days. Hold the inflow at A fixed in a rain-only comparison, then vary inflow and tailwater separately. Follow the recession for several days or until the water has drained or the window ends. Record overflow timing, ponded depth, wet duration, drainage, seepage and remaining tagged water.

## Files and provenance

- `monsoon_rainfall_context.png` plots the CHIRPS seasonal series and the October 2020 rain sequence with an ERA5 comparison.
- `chirps_may_oct_totals.csv` and `october_2020_daily_rainfall.csv` are the plotted data.
- `daily_rainfall_metrics_by_period.csv` contains daily threshold counts and rolling maxima for May–October and for August, September and October. ERA5 uses the 13.50° N, 103.75° E grid cell via Open-Meteo, with local calendar days. CHIRPS uses the source product's day labels and only the complete years supplied by the daily mirror.
- The two `source_chirps_*.csv` files preserve the underlying NOAA extracts. Seasonal percentiles are computed by linear interpolation on the sorted 1991–2020 totals.

Sources: [CHIRPS v2 monthly](https://coastwatch.pfeg.noaa.gov/erddap/griddap/chirps20GlobalMonthlyP05.html), [CHIRPS v2 daily](https://upwell.pfeg.noaa.gov/erddap/griddap/chirps20GlobalDailyP05.html), [ERA5](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels?tab=overview) via [Open-Meteo](https://open-meteo.com/en/docs/historical-weather-api), [Siem Reap provincial climate report](https://wastemanagement.gov.kh/wp-content/uploads/2016/10/2.TS1-CCAUD-Provincial-Strategy-Report-Final.pdf#page=107), [provincial IDF curves](https://wastemanagement.gov.kh/wp-content/uploads/2016/10/2.TS1-CCAUD-Provincial-Strategy-Report-Final.pdf#page=184), [Cambodian road design guidance](https://ncsd.moe.gov.kh/sites/default/files/2019-06/Non%20mandatory%20guidelines%20for%20FPR%20v1.pdf#page=24), [2011 Cambodia hydrometeorology case](https://www.unescap.org/sites/default/files/Cambodia_3.pdf#page=17), [2020 Cambodia Typhoon Committee report](https://www.typhooncommittee.org/15IWS/docs/Members%20REport/Cambodia/CAMBODIA_MEMBER%20REPORT_%202020.pdf#page=8), [NASA GPM IMERG](https://gpm.nasa.gov/data/imerg), [NOAA IBTrACS](https://www.ncei.noaa.gov/products/international-best-track-archive).
