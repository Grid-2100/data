# GB electricity observations and vintages

The first live captures were made on 22 December 2026 at 12:13 UTC. Historical
files are a separate snapshot. Its directory date identifies when the backfill
was started. Each file has its own actual receipt time.

## What the series mean

| Dataset | Time and identity | Use |
| --- | --- | --- |
| [NESO Historic Demand Data](https://www.neso.energy/data-portal/historic-demand-data) | GB settlement date and period, converted to half-hour UTC intervals | National demand (ND) and transmission system demand (TSD) in MW. Preserve all other columns, including any forecast/actual flag. |
| [Elexon GP9](https://www.elexon.co.uk/bsc/data/open-settlement-data/) | GSP, group, settlement date and period, flow run date, settlement run type, CDCA run and aggregation date | Individual GSP meter volumes. Preserve estimate and import/export indicators and every run. |
| [PV_Live](https://api.pvlive.uk/pvlive/gdocs) | Half-hour **ending** at datetime_gmt, with updated_gmt where supplied | Estimated embedded PV generation in MW, installed and effective capacity, site counts and uncertainty fields where provided. National GSP 0 excludes Solar BMUs. |
| [Elexon Insights](https://developer.data.elexon.co.uk/) | UTC startTime and publishTime, retaining settlement labels, fuel or boundary | INDO initial national demand, FUELINST instantaneous five-minute generation by fuel, NDF and TSDF half-hour demand forecasts in MW. |

Keep valid time, forecast issue time, provider publication time and receipt time
separate. Issue time is unknown unless explicitly supplied. Elexon publication
and Sheffield update timestamps have different meanings. Do not use either
as a substitute for local receipt time. GP9 run dates have day precision.
Check volume units and direction conventions before deriving net MW. Selecting
one run and mapping its GSP to a region are separate research decisions.
Do not sum settlement revisions, or sum forecast boundaries to estimate GB demand.

## Coverage checks on 22 December 2026

- The 26 annual NESO CSVs gave 454,368 distinct half-hours from 1 January 2001
  through 1 December 2026, with no missing ND, gaps or duplicates. NESO publishes
  this series about 21 days in arrears and makes retrospective corrections.
  The 2023 CSV uses two-digit years. Local midnight in Europe/London plus
  elapsed half-hours in UTC handles 46- and 50-period days.
- The national PV_Live snapshot has 244,969 distinct half-hour end labels from
  1 January 2013 00:00 to 22 December 2026 12:00 UTC, with no gaps or missing
  generation. Earlier national probes were empty. Regional probes for GSP 1
  and PES 10 found 2014 data and empty 2013 responses. The backfill requests
  2014 onwards for 334 GSP regions and 14 PES regions. The 2014 and 2026
  conversions for both sample regions had no gaps or duplicates through their
  cutoffs (17,520 and 17,065 half-hours respectively). Check each manifest
  for empty results, gaps and duplicate labels. A missing interval is unknown.
- The seven published GP9 ZIPs are organised by flow year (2020–2026).
  The first ZIP includes settlements going back to 5 May 2018. Coverage of
  those early settlements can be sparse. The date of the earliest row alone
  establishes neither continuous coverage nor availability of all runs.
- The [NESO boundary releases](https://www.neso.energy/data-portal/gis-boundaries-gb-grid-supply-points),
  lookup and changelog stay in provider formats. Retain PV_Live GSP and PES lists
  with the snapshot. Sheffield can recalculate historical series on newer
  boundaries. Its guide identifies the 20260209 boundary edition as of June
  2026. IDs can represent aggregates. Check each vintage before joining.
- The [capacity archive](https://api.pvlive.uk/capacity) selection covers GSP
  totals and monthly breakdowns, including system size when published.
  The 20240903 and 20241210 releases share a filename. An edition prefix
  disambiguates a filename from another release. CSV fields stay as strings
  in these tables to accommodate changing schemas. Cast within each edition.
  The [PV_Live guide](https://api.solar.sheffield.ac.uk/pvlive/gdocs) describes
  installed DC MWp and degradation-adjusted effective capacity. Keep both
  separate from inverter AC ratings, export limits and metered power. The
  November 2026 release also lists smaller-area and partly aggregated site
  files now queued separately in the [DER archive](../der/README.md).
  See [DER matching and overlap](../../der-registers.md)
  before combining Sheffield estimates with register data.

## Comparing NESO columns in the historical explorer

On 22 December 2026 we checked all 26 annual files in the 2026-12-22
snapshot. The continuity check above applies to **ND**. The separate **TSD**
column is null throughout 2001–2004. A further 4,797 TSD readings are zero
while ND is positive. These zeros occur in the provider CSVs and the
standardised Parquet. The following ranges are UTC, end exclusive.

| Start | End | Half-hours |
| --- | --- | ---: |
| 2005-01-01 00:00 | 2005-03-31 23:00 | 4,318 |
| 2009-08-29 00:00 | 2009-08-30 00:00 | 48 |
| 2010-07-09 00:00 | 2010-07-10 00:00 | 48 |
| 2010-07-13 00:00 | 2010-07-14 00:00 | 48 |
| 2012-05-29 00:00 | 2012-06-04 00:00 | 288 |
| 2012-06-11 00:00 | 2012-06-11 23:00 | 46 |
| 2012-10-13 23:30 | 2012-10-14 00:00 | 1 |

Flag these as suspect and exclude them from default TSD comparisons. Keep
the corresponding ND observations. Their cause is unconfirmed. Recheck
the ranges against each future edition.

Embedded wind is null through 2006 and first nonzero on 28 October 2007.
Embedded solar is null through 2008 and first nonzero on 1 April 2010.
The intervening runs of zeros alone cannot establish the onset of generation.
Keep field-specific coverage separate from file coverage.

## Grid frequency and rolling transmission demand

The live worker polls two NESO series through Elexon every five minutes.
Both have a 23-hour first window and one hour of subsequent overlap.
The first capture at 09:55 UTC on 23 December 2026 retained 5,515 consecutive
15-second frequency readings and 274 consecutive five-minute demand readings.
Keep measurement, interval and actual receipt times distinct. The API does
not give publication times for these responses.

- [Rolling System Demand](https://bmrs.elexon.co.uk/rolling-system-demand)
  is a five-minute average of positive supply, including station auxiliaries,
  pumping and exports. The published calculation floors negative fuel
  categories at zero. Keep recordType and startTime. Do not splice this
  series into national demand or replace it with a signed FUELINST sum.
- [Elexon system frequency](https://bmrs.elexon.co.uk/rolling-system-frequency)
  uses measurementTime in UTC. On 23 December 2026 the API returned all
  5,760 slots for 30 August 2021 and none for 27–29 August 2021. That probe
  establishes an observed boundary only. We archive live samples and the
  initial gap between the monthly archive and live collection.
- The 1–22 December 2026 Elexon backfill contains 125,912 readings. The
  response for 3 December lacks 808 slots between 10:45:45 and 14:08:00 UTC.
  Zero Hz at 14:08:00 that day and at 13:50:15 on 8 December should be
  flagged as suspect. Keep them in the archive and avoid interpolating
  across the gap. Compare with NESO's December release when available.
- [NESO System Frequency](https://www.neso.energy/data-portal/system-frequency-data)
  provides one-second files from January 2014, through November 2026 in
  the first index. Read the monthly manifest for missing and duplicate
  counts. Retain native CSV or ZIP files. Apply explicit numeric offsets
  where present. NESO documents GMT from January 2020. For earlier files
  without offsets, valid_time remains null except for March–September 2014.
  Select valid_time, frequency and receipt fields before combining years
  because source_time can be offset-naive in those early files.
  The August–November 2026 files omit the clock at midnight. Expand those
  labels only when followed by 00:00:01 of the same day.
- The March–September 2014 files retrieved on 23 December 2026 cover UTC
  months labelled in UK civil time. Each ends at 00:59:59 on the first day
  of the following month. We infer UTC valid_time only if every source_time
  in order matches the complete UTC month displayed in Europe/London,
  including the jump from 00:59:59 to 02:00:00 on 30 March. The manifest
  identifies the inferred clock. All 18,489,600 readings matched the CSVs
  with no missing or duplicate UTC seconds. Join on valid_time to avoid
  shifting summer readings by an hour. The October file follows the same pattern
  but repeats the 01:00 hour on 26 October. Both occurrences are preserved
  with null valid_time. Its duplicate count refers to local labels.
- Prefer the one-second archive for retrospective work and the Elexon
  receipt history for replay. GB frequency measures system balance and
  cannot diagnose a voltage dip at a specific site.

Contains BMRS data © Elexon Limited copyright and database right 2026.
See the [BMRS data licence](https://www.elexon.co.uk/bsc/data/balancing-mechanism-reporting-agent/copyright-licence-bmrs-data/).
Supported by National Energy SO Open Data.

## Live coverage on 23 December 2026

There were no local live electricity polls between the 05:40 and 09:31 UTC
captures. After collection resumed, the overlapping Elexon queries recorded
INDO, FUELINST, NDF and TSDF publications from the interval. PV_Live revisions
superseded during the outage may be unrecoverable. Apply the actual morning
receipt cutoff in hindcasts. The frequency and rolling demand feeds started
later and cannot establish what was locally available during that interval.

## Point-in-time use

Every five minutes we fetch national PV_Live over 48 hours (30 days once per
UTC day) and Elexon publications with one hour of overlap. Elexon catch-up
is bounded to 23 hours per feed. The first poll after a long outage can leave
a gap. A five-minute poll can miss intermediate revisions. **First observed**
means the earliest local receipt we can prove. Historical backfills never
reconstruct a lost vintage.

The daily Parquet files retain the first receipt of each distinct row per UTC
receipt day. Use the earliest receipt across days for identical rows. For exact
poll membership, including a return to a previous value, read the compressed
JSON captures. In a forecast replay filter by receipt at or before the cutoff
before selecting a version. For example, to inspect national PV vintages at a
particular cutoff on the first day, run the following from the isolated environment.

```python
from datetime import UTC, datetime
from pathlib import Path
import polars as pl

root = Path("/mnt/wd_18tb/data/grid-2100/standardised/electricity")
cutoff = datetime(2026, 12, 22, 12, 20, tzinfo=UTC)
seen = (
    pl.scan_parquet(root / "live/pvlive/2026/12/22.parquet")
    .filter(pl.col("received_at") <= cutoff)
    .sort("received_at")
    .unique(subset=["gsp_id", "interval_end"], keep="last")
    .sort("interval_end")
    .collect()
)
```

The original provider licences apply. Credit Sheffield Solar under
[CC BY 4.0](https://www.solar.sheffield.ac.uk/pvlive/), retain the
[Elexon BMRS attribution](https://www.elexon.co.uk/bsc/data/balancing-mechanism-reporting-agent/copyright-licence-bmrs-data/)
for Insights and include “Supported by National Energy SO Open Data” for
[NESO](https://www.neso.energy/data-portal/neso-open-licence). Check GP9,
capacity files and third-party geodata separately before any redistribution.
Nothing is automatically published.
