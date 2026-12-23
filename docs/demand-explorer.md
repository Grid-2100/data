# Historical GB demand explorer – data notes

Jack's proposed first Grid 2100 visualisation would let people select series
and explore how historical GB national electricity demand varies with weather,
irradiance, prices and calendar effects. This note records requirements for
the data pipeline. The explorer is future work.

## Comparing series fairly

- Use NESO national demand (ND, MW) as the reference. Label TSD, INDO, GP9
  flows and forecasts separately. Check the [electricity guide](datasets/electricity/README.md)
  for missing and suspect values, including zero TSD with positive ND.
- Distinguish [five-minute transmission demand and frequency](datasets/electricity/README.md#grid-frequency-and-rolling-transmission-demand)
  from national demand. Flag the December 2026 frequency gaps and zero values.
  Join NESO frequency on valid_time. March–September 2014 uses inferred UTC
  after checking every local timestamp. Exclude samples with unknown UTC
  times, including the repeated clock hour in October 2014.
  Apply the 23 December [live capture caveat](datasets/electricity/README.md#live-coverage-on-23-december-2026)
  to power and [prices](prices-and-calendars.md#data-issues-for-the-explorer).
- Align on UTC interval bounds. Label British civil time and UTC offsets
  explicitly across clock changes. PV_Live uses end labels and NESO settlement
  periods use local dates. An end-labelled half-hour at 12:00 belongs with
  the interval starting at 11:30.
- Compare like quantities. For half-hour mean irradiance in W/m², sum both
  complete [CAMS](datasets/cams/README.md) quarter-hours in Wh/m² and multiply
  by two. A missing quarter leaves an incomplete half-hour. [ERA5](datasets/era5/README.md)
  hourly solar energy in J/m² divided by 3,600 gives an hourly mean. Compare
  it with the mean of two complete demand half-hours. Keep instantaneous
  weather samples distinct from interval averages.
- Report the common period, number of valid pairs, native resolution and
  excluded observations. Compare multiple correlations over common support.
  Two half-hours sharing one hourly price do not supply two independent
  price observations. Daily gas prices and policy indicators have the same
  issue. Check season, time of day and weekday effects before interpreting
  a correlation. A correlation alone cannot establish a causal response.
- Label the spatial selection, weights and fraction of valid cells. The
  offshore-inclusive weather crop extends beyond GB. Coastal masks and
  changes in the contributing population can change an average. For
  [UK PV](datasets/uk-pv/README.md), record active sites and capacity.
- Separate gaps in acquisition, provider masks, suspected placeholders and
  measured zeros. Preserve the originals. Keep gaps visible through aggregation.
  Avoid silently bridging a missing auction price with another index.
- Distinguish revised history from what was known at a forecast cutoff.
  Save the dataset revision or Icechunk snapshot, receipt time, publication
  time where known and any aggregation or filtering choices.
- For a [distributed capacity map](der-registers.md), show evidenced sites and
  area estimates separately. They overlap. Distinguish DC capacity, inverter
  AC rating and export limits. Label planning status, uncertain locations and
  missing dates. Only [59.5% of connected national ECR rows](diagnostics/der-ecr-2026-12-22.md)
  had a point, connection date and positive registered MW in the November 2026
  snapshot. No licence-area label identified Electricity North West in the
  [downloaded national export](datasets/der/README.md#coverage-and-access).
  Flag that region as uncertain. Do not assume connection dates are installation dates.
- For the [satellite archive](datasets/satellite/README.md#running-archive),
  show the selected UTC map time and scan interval if known. Reject nearby
  substitutions. FCI GeoColour uses static NASA city lights at night.
  Never interpret them as evidence of electricity use or power cuts.
  Leave gaps visible and label daily polar mosaics separately. A visible
  channel going dark at night says nothing about cloud cover. Satellite
  brightness is distinct from CAMS energy accumulated over a quarter-hour.
  The [proposed pre-2020 extension](diagnostics/meteosat-2001-2020.md)
  changes instruments and map layouts. Early images include coastline
  overlays. Check Shetland coverage and scan labels before comparison.

## Licence and attribution register

The [catalogue](../catalogue/datasets.json) holds the licence, source links,
credit and redistribution status per product. This summary identifies the
questions to resolve before public display. No publication has been approved.

| Series | Recorded terms and checks |
| --- | --- |
| ERA5, CAMS, PV_Live, OCF UK PV, Oxford COVID policies | CC BY 4.0. Credit the respective provider, link source and licence, identify versions and changes. Review gated access and site-level privacy for UK PV. |
| NESO demand, school holidays and GSP geography | NESO Open Data Licence. Include “Supported by National Energy SO Open Data”. Check third-party layers in geographical files. |
| Elexon Insights, including MID and system prices | BMRS data licence. Retain the required credit, year and link. Check the API terms separately. |
| NESO / Nord Pool N2EX | NESO lists its open licence and a separate rights notice. Review Nord Pool rights. |
| LCCC IMRP | UK Open Government Licence listed. Check upstream rights and attribution. |
| Elexon GP9, Sheffield capacity releases, ONS gas and Octopus Agile | Reuse terms need individual review. Do not extend another product's licence to these files. |
| DER source archives | Check each source's display and redistribution terms. Keep OSM independent pending ODbL review. Assess disclosure risk before displaying household aggregates. |
| EUMETView | Rendered SEVIRI and FCI maps are CC BY 4.0. Use the [credit and caching guidance](datasets/satellite/README.md#rights-and-release-checks). Redistribution of original sub-hourly Level 1 values is restricted. Check GIBS separately. |

Check public charts, data delivered to browsers, downloadable extracts and
bulk redistribution separately. Record decisions and evidence for each use
before release. The repository MIT licence applies to software. See the
[price and calendar assessment](prices-and-calendars.md) for source terms,
coverage checks and the December 2026 N2EX gap.
