# Grid 2100: archive inventory and Christmas acquisition plan

> Historical assessment before implementation. For authorised running downloads,
> validated pilots and recovery instructions, see [the operations runbook](operations.md).

Assessment date: **20 December 2026**. Status: **ready for review; bulk downloads
and new collection services have not been started**. Findings are a snapshot of
changing archives and provider services, not a guarantee of future availability.

The scope is independent data infrastructure for GB electricity forecasting.
Jack's corrections are incorporated: **acquire ERA5 irradiance as well as CAMS,
prefer CAMS in future ML experiments, and evaluate Dynamical.org and Google ARCO
ERA5 explicitly**. There is no training, website work or external publication.

## Decisions recommended

1. **Do not redownload the existing ECMWF ENS archive wholesale.** Its 384.65 GiB
   active Delta table has 51 members, daily 00 UTC initialisations since October
   2020, and forecasts to 360 hours. It is an H3 representation, however, with
   incomplete provenance and known missing fields. Treat it as an unapproved
   reuse candidate until the transformation and permission boundary is resolved.
2. **Acquire ERA5 regionally, initially through CDS.** The full requested period
   and domain are modest: about 162 GiB decoded single-level values and 235 GiB
   pressure-level values. Two successful one-hour GRIB probes suggest about
   83 GiB and 119 GiB of native files respectively, with substantial uncertainty
   in extrapolating a single winter hour. Include the four requested solar fields.
3. **Pilot ECMWF's own spatially tiled ARCO single-level store before a long CDS
   backfill.** It could accelerate 18 of the 33 fields. Google's public ARCO
   archive is accessible, but its hourly global chunks are a poor transfer match
   for this small region. Neither alternative pressure-level offering inspected
   is a complete replacement for the requested hourly six-variable/eight-level set.
4. **Configure ADS and test CAMS v4.6_rev2.** The current gridded form offers
   2005–2025, not recent 2026. Its 0.1°, 15-minute product is feasible within the
   budget, but actual packed sizes, missing-pixel coverage and scaling need a
   small authenticated sample. Preserve all eight component/sky combinations.
5. **Download the public OCF UK PV snapshot early.** It is only 5.82 GiB; the
   existing Hugging Face token already passes the gate. Pin its revision and
   retain metadata, bad-data annotations and both cadences.
6. **Prioritise live receipt/revision capture once the plan is approved.** Missed
   historical revisions cannot necessarily be recovered later. Use a small
   systemd service, not a session-dependent process. Existing NWP timers remain
   untouched. Run HF/live work alongside one coordinated Copernicus pipeline.

The [catalogue design](catalogue-design.md), [initial dataset register](../catalogue/datasets.json),
[selection specification](../config/acquisition-plan.json) and
[storage configuration](../config/storage.example.toml) make these choices
reviewable. The reliability design still needs implementation and failure tests
before unattended bulk operation.

## What was inspected and changed

Read-only inspection concentrated on the six archive locations in the brief,
using directory listings, public-weather README/lineage files, Delta transactions
and checkpoint statistics, representative Parquet files, and Icechunk metadata
and small coordinate/status arrays. It did not scan all weather payloads or
multiple terabytes. Private site-coordinate mappings and confidential NGED
electricity data were excluded. Existing repositories, environments, symlinks,
archives and timers were not changed.

Changes are confined to this Grid 2100 repository: an isolated uv environment,
locked dependencies, diagnostic programs, small metadata reports, proposed
catalogue/configuration and documentation. The only retrieved ERA5 weather
payloads were **two fixed one-hour diagnostics totalling 949,916 bytes**; these
are in ignored local scratch storage. No substantial CAMS, ENS, HF or live
archive was acquired. Small public/live API responses checked connectivity only.

### Workstation and credentials

| Resource | Rechecked result | Consequence |
|---|---|---|
| External HDD | `/mnt/wd_18tb`, ext4, UUID `ade51883-6eb4-414e-b61a-90056fb16bb4`; about 6.63 TiB free | Proposed 3 TiB project cap is feasible |
| Data SSD | `/mnt/data`, ext4, UUID `10423dde-b368-4035-9929-3f3936484a60`; about 306.8 GiB free | 150 GiB project cap leaves headroom; other jobs are active |
| Root filesystem | About 330 GiB free | Code, state and small diagnostics only |
| `/tmp` | RAM-backed | Never stage substantial data here |
| User systemd | `Linger=yes`; existing NWP timers active | Independent user services can survive logout; reboot/mount recovery still needs testing |
| CDS | `~/.cdsapirc`, mode 0600; authentication and actual retrieval succeeded | Ready for the next phase |
| ADS | No configured ADS credential found; public form accessible, authentication untested | Jack needs to establish ADS access |
| Hugging Face | Token present and valid; gated `metadata.csv` access succeeded | Ready for pinned public snapshot download |

Host-level checks confirmed both data filesystems are actually mounted read/write.
The Codex sandbox exposes them read-only, which is desirable for this assessment.
Narrow read-only checks outside the sandbox were needed for asynchronous
Icechunk/Zarr inspection. No credential values were printed or saved in reports.
Free space is a point-in-time measurement, not a reservation.

## Existing ECMWF ENS: the most valuable reuse candidate

Source: `/mnt/data/nged-substation-forecast/data/NWP`. Reproducible evidence:
[Delta inventory and four samples](diagnostics/ens-delta-2026-12-20.json).

| Property | Observed result |
|---|---|
| Snapshot | Delta version 2631, checkpoint 2599; table ID `2d683ebf-462e-439f-99ee-19d06355c942` |
| Active size | 2,257 Parquet files, 413,017,067,439 bytes = **384.65 GiB**; excludes obsolete/untracked files |
| Initialisations | **00 UTC daily, 2020-10-15 through 2026-12-20** |
| Missing daily run | **2024-01-03** |
| Ensemble | **0–50**, all 51 members in each of four sampled runs |
| Leads | **0–144 h every 3 h; 150–360 h every 6 h**: 85 lead times |
| Spatial representation | **1,671 H3 resolution-5 cells**, irregular footprint |
| Cell-centre bounds | 49.65249–61.06059° N; −8.88966–1.97918° E |
| Rows | 7,243,785 per run = 1,671 × 51 × 85; 16,349,222,745 in transaction statistics |
| Time information | `init_time`, `valid_time`; no reliable historical publication/receipt columns |

The four sampled initialisations were 2020-10-15, 2022-09-10, 2024-05-01 and
2026-12-20. They have complete member/cell/lead coordinate combinations and no
floating NaNs in the physical floating columns examined. This is strong evidence
for the table's layout, **not an exhaustive validation of every run's values**.
Absent columns and nulls are separately accounted for.

There are 14 weather fields: 2 m temperature and dewpoint; U/V at 10 and 100 m;
surface and mean-sea-level pressure; 500 hPa geopotential height; downward
short-wave and long-wave flux; precipitation rate; total cloud cover; and
categorical precipitation type. Local field metadata does not record units or
the full transformation lineage. The apparent correspondence to Dynamical's
field names is useful evidence, not sufficient proof of identical values/units.
Wind gusts, 850/925 hPa temperature and 850/925 hPa height are not in this table.

Important limitations:

- **Total cloud cover is physically absent in 599 daily partitions from
  2024-04-01 through 2025-11-20.** Missing Delta null statistics must not be read
  as zero nulls. Representative Parquet schema checks confirmed the boundaries.
- Precipitation type is all-null in 226 runs, 2024-04-01 through 2024-11-12.
  Radiation/precipitation fields have the expected missing lead-zero entries;
  the transaction statistics also show small numbers of extra missing
  short-wave/precipitation values. The upstream validation report documents
  related product gaps; simply re-fetching the same upstream product will not
  necessarily repair them.
- H3 centres are **not the original rectangular latitude/longitude grid**.
  An inspected native-grid-to-H3 comparison matched only 835 of the 1,671 cells.
  The original mapping/regridding cannot be reconstructed safely by treating
  H3 centroids as original grid nodes. The bounds are GB-sized, but coastline
  and island completeness have not been established.
- Delta commits and file modification times are backfill/write history, not
  proof of historical forecast availability. They cannot prevent leakage by
  themselves.

**Recommendation:** defer any copy or dependency. Confirm whether this
representation is an independently reusable public-data transformation, recover
its provenance and exact grid mapping, and verify source units. If it falls
within the prohibited OCF/NGED derived-output boundary, acquire a clean upstream
subset instead. Even in that case, this inventory prevents an unnecessary
duplicate of the entire 15-day archive: target the missing/native-grid fields
and useful ≤72-hour horizons first. Preserve member IDs throughout.

### Related local weather holdings

| Holding | What is actually present | Reuse implication |
|---|---|---|
| HDD `ECMWF-ENS-BACKFILL-CONTROL` | About 15.2 GB of extracted NPZ; **control member only**, 1,105 dates 2021-03-21–2024-03-31; missing 2022-09-10; 50×69 grid, N61.25/S49/W−12/E5; 12 fields, 85 leads | Native-grid extract with public source lineage, but transformed output requiring the same permission check; not a 51-member substitute |
| National-demand study `era5/records` under `/mnt/data/nged-ml-research/00793-national-demand-gb-part-1-data-benchmarks-and-gam/` | 44 six-month records; t2m and ssrd, 2016-01–2026-11; 49×45 grid, N61.5/S49.5/W−8.75/E2.25 | Small, narrower, project-derived subset; useful inventory evidence, not an automatic dependency |
| Same study `ens_t925` | 2,249 run stores, 2020-10-15–2026-12-12; 51 members, 25 leads 0–72 h; same 49×45 grid; temperature in °C | Potential supplementary field, pending provenance/permission; avoid reflexively downloading it again |
| AIFS / AIFS ENS study downloads | 12 spatial cells; deterministic from April 2024, ensemble from July 2025 through September 2026; ensemble metadata shows 51 members | Site extracts, not a GB gridded archive; private point mappings excluded |
| GFS / GEFS study downloads | Nine cells; roughly 144 MB / 1.05 GB; metadata indicates GFS from May 2021, GEFS from October 2020 through September 2026 | Same limitation; member completeness not independently sampled |
| UKV study downloads | AWS/CEDA site crops with differing licence provenance | Not a national grid; keep public AWS and CEDA terms distinct |
| WeatherNext 3 `trial_area.zarr` | 271 initialisations, 360 lead slots, 10×11 grid; six mean weather fields, **no member dimension** | Does not meet the ensemble-member or national-coverage objective |
| Other reanalysis/observations | Small ERA5 solar/wind extracts; CAMS point series and EAC4 aerosol data; CERRA, ICON-DREAM-EU, NORA3 and SARAH3 subsets; public MIDAS Open station material | Not substitutes for the proposed regional ERA5 or gridded CAMS archives; only metadata-level inventory where not central to this assessment |

The missing 2022-09-10 control-backfill date **is present in the main Delta
table**, and was sampled there. Some study scratch locations may retain original
provider files; those could be more suitable reuse candidates than derived
tables, but their exact equivalence and licence lineage remain unverified.
Do not import private site lists, study-derived outputs or source code to exploit
these overlaps. A clean reacquisition of these small subsets costs relatively
little compared with the full ENS archive.

### Existing HDD Icechunk NWP archives

Eight pinned snapshots were inspected, including actual coordinates, status and
member arrays; see [Icechunk inventory](diagnostics/local-icechunk-2026-12-20.json).
They expose a common configured crop N61.5/S49/W−10/E3.5, but actual provider
coverage is decisive. Preallocated January 2026 initialisation axes do **not**
mean January weather data exist: status zero means not archived.

| Product | Nonzero-status coverage in 2026 | Complete / partial / missing runs | Ensemble and leads |
|---|---|---|---|
| ICON-D2 | Sep 24 18 UTC–Dec 20 15 UTC | 696 / 0 / 0 | Deterministic; ≤48 h; some radiation at 15 min |
| ICON-D2 EPS | Same | 696 / 0 / 0 | 20 members, hourly leads ≤48 h |
| ICON-EU EPS 13 km | Sep 24 18 UTC–Oct 6 00 UTC | 45 / 1 / 0 | 40 members, ≤120 h |
| ICON-EU EPS 10 km | Oct 6 06 UTC–Dec 20 12 UTC | 302 / 0 / 0 | 40 members, ≤120 h |
| ICON-ART-EU 13 km | Sep 24 18 UTC–Oct 6 00 UTC | 46 / 0 / 0 | Deterministic; radiation/aerosol-oriented fields |
| ICON-ART-EU 10 km | Oct 6 06 UTC–Dec 20 12 UTC | 302 / 0 / 0 | Deterministic; grid/version transition is explicit |
| MOGREPS-UK | Aug 27 16 UTC–Dec 20 14 UTC | 2,748 / 6 / 5 | **3 slots per hourly initialisation**, ≤126 h |
| MOGREPS-G | Aug 28 18 UTC–Dec 20 06 UTC | 454 / 1 / 0 | **18 slots every 6 h**, ≤246 h |

ICON-D2's actual 92,512 selected cells reach only **57.98° N** and extend west
only to **−4.16°**. As Jack confirmed, this is expected from ICON-D2's limited-area
model domain centred over Germany. The configured crop selects its intersection
with that domain; the uncovered parts of GB are not an acquisition gap.
ICON-EU's 6,634/11,772 EPS cells cover the broader GB box. MOGREPS-UK has
349,258 cells in a rotated-grid bounding rectangle extending approximately
48.74–61.69° N and −12.76–5.72° E. MOGREPS-G has 3,216 cells, approximately
49.03–61.41° N and −9.98–3.23° E.

MOGREPS-UK includes 1.5 m temperature, wind, cloud and radiation. The current
MOGREPS-G local schema has wind and radiation but **no temperature or cloud**.
For both products, preserve `realization(init_time, member)`; storage slot
numbers alone are not a persistent provider member identity. Shared step axes
also do not imply every variable exists at every step. `archived_at` helps with
local archival history but is not necessarily first receipt or publication.

Public lineage is available in Jack's existing
[NWP GB Source Cooperative distribution](https://source.coop/jack-kelly/nwp-gb)
and its [README](https://data.source.coop/jack-kelly/nwp-gb/README.md): DWD fields
are CC BY 4.0; the current Met Office AWS distribution is CC BY-SA 4.0. These
are useful reuse candidates independent of study-site extracts, but local/public
snapshot equivalence and transformation permission still need documenting.
Nothing was published or changed during this assessment. Avoid downloading a
second copy of these stores merely to establish Grid 2100 paths.

## ERA5 acquisition routes and field semantics

### Regional CDS: complete selection, tested successfully

The current [single-level](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels)
and [pressure-level](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-pressure-levels)
forms accept the specified domain and requested variables. The saved
[form metadata](diagnostics/cds-forms-2026-12-20.json) advertises coverage through
2026-12-14 at inspection. Resolve the latest available **complete hours** at run
time rather than assuming a form's end-date label proves all 24 hours exist.

The proposed single-level set has **33 hourly variables**: temperature/dewpoint/
skin temperature; U/V wind at 10/100 m; gust; four cloud fractions; surface/MSL
pressure; boundary-layer height; precipitation; snowfall/snow depth; four soil
temperatures; four soil-water layers; SST; sensible/latent heat flux; and four
solar quantities. The exact names, eight separate static variables, pressure
levels and six pressure variables are in the
[machine-readable selection](../config/acquisition-plan.json).

The solar fields are surface downward short-wave radiation, direct solar
radiation at the surface, and their clear-sky counterparts. ERA5 does not need
to reproduce CAMS's component naming to be retained as an independent source.
Any derived diffuse/direct-normal values require explicit geometry and
conversion metadata, rather than silently renaming provider variables.

Two small requests for **2001-01-01 12 UTC** returned 33 single-level and 48
pressure-level GRIB messages, 389,372 and 560,544 bytes respectively. ecCodes
decoded every message and verified the requested 89×65 grid, bounds, valid
time, level/field identities, units, missing-value counts and finite ranges.
Most values were packed at 16 bits; snow depth used 24 bits. Submission to
completion was roughly 31–32 seconds per request; transfer itself was under a
second. These prove credentials and selection correctness, **not sustained
throughput or monthly queue latency**. Evidence: [request results](diagnostics/cds-samples-2026-12-20.json)
and [decoded validation](diagnostics/cds-sample-validation-2026-12-20.json).

Use the current `/api` client configuration and `data_format: grib`,
`download_format: unarchived`, `product_type: [reanalysis]`, with explicit calendar
dates/times and `area: [north, west, south, east]`. Pressure levels are strings in
the request. Monthly jobs contain 24,552 single-level fields or 35,712
pressure-level fields in a 31-day month. Preflight current request limits;
published numeric limits have changed and must not be treated as permanent.
See [API setup](https://cds.climate.copernicus.eu/how-to-api).

**Provider policy affects scheduling:** ECMWF's October 2026
[Data Stores service-protection notice](https://forum.ecmwf.int/t/data-stores-service-protection-measures-affecting-data-downloads-and-account-access-cds-ads-ewds-ecds/15481)
asks for sequential requests. Start with **one active request across our
Copernicus products**, persist its job ID, wait for completion/download, then
submit the next. Do not enqueue the full history or launch separate competing
SL, PL and CAMS workers. Coordinate with any other jobs using Jack's account.

ERA5T and final ERA5 must remain distinguishable. Recent data are provisional;
finalisation is typically months later. Plan a scheduled reconciliation of the
recent tail, retaining revision lineage rather than silently replacing values.
Use current [CC BY licence terms](https://cds.climate.copernicus.eu/licences/cc-by)
and capture the dataset citation/DOI and downloaded licence text in the eventual
manifest. Reanalysis is not a historical operational forecast.

Semantics to preserve, supported by decoded fields and the
[ERA5 documentation](https://confluence.ecmwf.int/spaces/CKB/pages/197702790/ERA5+data+documentation):

- Hourly accumulated solar energy and heat fluxes are in **J m⁻²** over the
  preceding hour in this CDS product; divide by 3,600 for interval-average
  W m⁻². Do not difference already hourly accumulations again. Keep native GRIB
  reference time, step range and valid time; in the probe accumulated fields had
  reference time 06 UTC, steps 5–6, valid time 12 UTC.
- Temperature is K; pressure Pa; soil moisture m³ m⁻³; precipitation/snowfall m
  of water equivalent; snow depth is also water equivalent, not physical snow
  thickness. Cloud cover is a fraction. Heat-flux sign conventions matter.
- Pressure-level geopotential is m² s⁻², not geopotential height; vertical
  velocity is Pa s⁻¹, not m s⁻¹; relative humidity is %. A height conversion is
  a distinct documented transformation. Gust is a maximum over its documented
  processing interval, not an instantaneous wind sample.

### Google ARCO ERA5: accessible, inefficient for this regional backfill

The [Google ARCO project](https://github.com/google-research/arco-era5) is a
valuable public source. Its current consolidated metadata was fetched without
authentication. The inspected store is
`gs://gcp-public-data-arco-era5/ar/full_37-1h-0p25deg-chunk-1.zarr-v3`;
despite the suffix, its metadata describes **Zarr format 2**. Validity attributes
show final data through 2026-09-30 and ERA5T through 2026-12-14. These are
advertised extents, not a full per-chunk completeness audit.

The decisive local finding is chunk shape: **one hour × the entire 721×1,440
globe** for surface fields, and **one hour × all 37 levels × the whole globe**
for pressure fields. A small `.sel()` does not make a compressed chunk smaller
on the wire. Our 5,785-cell crop has approximately 179× horizontal read
amplification; selecting eight of 37 pressure levels raises that to about 830×
relative to the desired output values. Relative humidity is absent from the
inspected store; specific humidity is not an interchangeable requested field.

HEAD requests to representative chunks found about 2.34 MB for one t2m hour,
1.65 MB for ssrd and 84.83 MB for one all-level temperature hour. Holding those
single-chunk sizes constant over the period would transfer about **497 GiB for
t2m alone**, or **17.6 TiB for pressure-level temperature alone**. These are
illustrative transfer estimates, not measured totals. The output crop would be
small, but the repeated global downloads are unnecessary. Evidence is in
[provider probes](diagnostics/provider-probes-2026-12-20.json).

Use Google ARCO for selected global hours or consider a separate cloud-side
regional extraction if later justified; no cloud resources or costs have been
committed. It is not the preferred direct workstation Christmas backfill route.

### ECMWF ARCO and another spatially chunked alternative

The official [single-level ARCO guide](https://confluence.ecmwf.int/spaces/CKB/pages/505390919/ERA5+hourly+Analysis+Ready+Cloud+Optimised+ARCO+data+on+single+levels+from+1940+to+present+Product+User+Guide+PUG)
offers a geographically chunked store. Existing CDS credentials successfully
authenticated a metadata request. Its chunks are **67,584 hours × 4×4 cells**,
about 7.7 years per small tile, a much better shape for a long regional history.
Of its 20 weather variables, **18 overlap our 33 requested fields**; the rest,
including several soil/cloud/snow/clear-sky fields, still need another route.
See [captured metadata](diagnostics/cds-arco-metadata-2026-12-20.json).

Before choosing a hybrid, fetch one bounded tile, compare a common time/field
with CDS, check valid extents and packing, and measure bytes/time. No weather
chunk from this store was downloaded in this assessment. Keep a conservative
single request stream and respect any volume limits; ARCO is not a reason to
bypass service policies. A hybrid is worthwhile only if its speed gain exceeds
the cost of maintaining two routes and reconciling their revisions.

Official [pressure-level ARCO](https://confluence.ecmwf.int/spaces/CKB/pages/639215289/ERA5+Analysis+Ready+Cloud+Optimised+ARCO+data+on+pressure+levels+from+1940+to+present+Product+User+Guide+PUG)
is **six-hourly on 13 levels**, missing requested 975, 950 and 900 hPa. It does
not meet this task's hourly selection. CDS remains the complete route.

The public [Earthmover ERA5 AWS archive](https://registry.opendata.aws/earthmover-era5/)
is another candidate: inspected Icechunk temporal chunks use 8,736 hours ×
12×12 cells, and pressure chunks isolate one level. The pinned metadata actually
ends **2026-06-30**, despite differing registry/update descriptions. Its field
and pressure-level selection is also incomplete for this brief. Consider it a
secondary regional-access pilot, not a complete drop-in replacement. See
[snapshot evidence](diagnostics/earthmover-era5-2026-12-20.json).

## CAMS gridded solar radiation

The [ADS gridded product](https://ads.atmosphere.copernicus.eu/datasets/cams-gridded-solar-radiation)
matches the intended use: approximately 0.1° grid, 15-minute data, four components
(global horizontal, direct horizontal, diffuse horizontal, direct normal), each
under all-sky and clear-sky conditions. The current public request form offers
**2005–2025** and versions 4.5, 4.6 and **4.6_rev2**; a
[saved form](diagnostics/cams-form-2026-12-20.json) records the actual choices.
Monthly NetCDF files are the natural retrieval units.

Use a consistent **v4.6_rev2** history if the authenticated pilot confirms the
full range. Version 4.6 extends coverage north of 60° N to approximately 66° N,
which matters for Shetland. The revision adds Himawari coverage elsewhere but
should still be recorded explicitly. The product is land/coast oriented;
sea/out-of-view pixels and retrieval failures can be missing. Check all GB
islands against the returned mask rather than assuming a bounding box proves
coverage. Product/version and packing details are described by the
[CAMS gridded service documentation](https://www.soda-pro.com/help/cams-services/cams-radiation-service/download-gridded-dataset).

**Units are integrated Wh m⁻² for a 15-minute interval ending at the timestamp
in UTC.** Multiply by four for interval-average W m⁻². A half-hour average is
the sum of the two interval energies divided by 0.5 hours. DNI is normal to the
solar beam, not horizontal; check GHI ≈ direct-horizontal + diffuse-horizontal
within packing/rounding tolerances. Retain all eight native quantities.

Do not apply v4.5's legacy integer scaling/fill conventions to a v4.6 file by
guesswork. Decode NetCDF CF `scale_factor`, `add_offset` and fill values once,
preserve those attributes and verify with known values. Never treat missing
pixels as zero irradiance. Final confirmation of timestamp bounds, actual
packing, returned coordinates and masks requires a downloaded sample; ADS
authentication was not available during this assessment.

The gridded archive is updated on a much slower, annual schedule than the
point time-series service, with an approximately six-month publication lag
described by the provider. **Do not promise a gridded 2026 tail now.** The
[CAMS time-series documentation](https://confluence.ecmwf.int/spaces/CKB/pages/266592908/CAMS+solar+radiation+time-series+data+documentation)
describes a distinct service that can help validate selected sites or recent
conditions; querying every grid cell through it would be a poor substitute for
the gridded archive. The public full-domain file mirror is also unlikely to be
more efficient than a regional ADS selection.

Provisional GB box: N61.5/S49.5/W−9/E2.5. Budget at most 121×116 grid points for
this selection; actual centres may be offset by 0.05°. Preserve a grid version
and geographic mask. Current product licensing is CC BY 4.0; retain DOI
`10.24381/9ab61afa`, source/version attribution and licence evidence.

**Jack's intervention:** sign into ADS, accept the product's current terms, and
put the ADS profile API credential in a separate protected configuration file
such as `~/.config/grid-2100/adsapirc`. Use the ADS-provided current URL/key format;
do not replace working `~/.cdsapirc` or paste tokens into chat/Git. Then perform
one small regional/time selection before approving the full history. See
[ADS API setup](https://ads.atmosphere.copernicus.eu/how-to-api).

## ECMWF ENS upstream strategy: Dynamical first, targeted supplements

[Dynamical's 15-day ENS collection](https://dynamical.org/catalog/ecmwf-ifs-ens-forecast-15-day-0-25-degree/)
provides daily 00 UTC forecasts from 2020-10-15, all 51 members and 85 lead times
to 360 hours. Current STAC metadata was fetched successfully. Use the current
STAC asset URL, not an old tutorial's `data.dynamical.org` endpoint: the active
asset is an Icechunk store under the `dynamical-ecmwf-ifs-ens` S3 bucket.
The collection carries CC BY 4.0 and ECMWF attribution/terms.

Its weather variables include already deaccumulated flux/rate representations:
radiation W m⁻² averaged over the preceding step, precipitation kg m⁻² s⁻¹,
temperatures °C, cloud %, and geopotential height m. Preserve these semantics
and distinguish them from raw ERA5/ECMWF accumulated energy. Its
[validation report](https://dynamical.org/catalog/ecmwf-ifs-ens-forecast-15-day-0-25-degree/validation/)
is part of provenance: the known cloud and precipitation-type gaps, missing
values and value-quality caveats should travel with any subset.

Read efficiency still matters. The current data chunks group one initialisation,
**all 85 leads and all 51 members**, with 32×32 spatial tiles; shards are larger.
Selecting 0–72 h can reduce retained output without proportionally reducing
downloaded bytes. Benchmark regional reads and confirm range-request behaviour
before a multi-year supplement. Do not copy a global store.

For additional issue times, the
[six-day virtual ENS collection](https://dynamical.org/catalog/ecmwf-ifs-ens-forecast-6-day-0-25-degree-virtual/)
starts in April 2024 and offers four cycles per day. It has different group/
field coverage; geopotential is only populated for the control in the documented
pressure product. A virtual store depends on remote source objects and is not
itself a locally durable weather archive. Pin its metadata, retain individual
members and materialise only the approved regional selection. Start by avoiding
duplicate 00 UTC fields already verified elsewhere. This remains a proposed
supplement, not an acquisition started here.

For pre-2020 history, investigate [TIGGE](https://www.ecmwf.int/en/forecasts/datasets/tigge-global-medium-range-ensemble-forecasts-multiple-nwp-centres-2006),
which starts in October 2006 and is now exposed through the
[ECMWF Data Store](https://ecds.ecmwf.int/datasets/tigge-forecasts).
Check product-specific cycles, resolution, fields, licences and authentication
with a pilot; old ECMWF Web API instructions should not be assumed current.
This is a longer-term extension, not a default multi-terabyte Christmas task.

## Public OCF UK PV snapshot

The upstream [Hugging Face dataset](https://huggingface.co/datasets/openclimatefix/uk_pv)
is public but automatically gated. Existing credentials pass both token checking
and gated file access. Pin revision
**`02f17566e1b1a56dc8fd25cfabec67f065066e07`**, last modified 2025-10-08.
The API file manifest contains **263 files, 6,249,299,834 bytes (5.82 GiB)** and
matches the repository's sibling list; available LFS checksums are retained in
the [probe report](diagnostics/provider-probes-2026-12-20.json).

| Component | Coverage/count | Bytes |
|---|---|---:|
| Thirty-minute files | 174 months, November 2010–April 2025 | 4,648,478,636 |
| Five-minute files | 83 months, January 2018–November 2024 | 1,598,034,351 |
| Metadata, bad-data annotations, card and ancillary files | Include all upstream files, including `metadata.csv` and `bad_data.csv` | Remaining ~2.8 MB |

Retain original files, licence/card and revision manifest. The card specifies
CC BY 4.0 and DOI `10.57967/hf/0878`. Thirty-minute `generation_Wh` values
represent interval energy with end timestamps; mean watts are twice Wh.
Five-minute values are described as instantaneous samples encoded using Wh
scaling; the card's conversion is ×12 to watts. **Do not treat them as true
five-minute integrated energy or assume summation reproduces the half-hourly
series.** Preserve documented missing month-boundary midnight rows and bad-data
annotations as quality information. Do not silently impute or discard them.
No private OCF or NGED distribution is needed.

## Live archival: preserve revisions from the start

### PV_Live

A national endpoint request to `https://api.pvlive.uk/pvlive/api/v4/gsp/0`
succeeded. The [API guide](https://api.solar.sheffield.ac.uk/pvlive/gdocs) and
[PV_Live product page](https://www.solar.sheffield.ac.uk/pvlive/) document national
half-hourly estimates and a CC BY 4.0 licence. These are modelled embedded PV
estimates, not a census of metered generation; Solar BMUs are excluded. Capture
`updated_gmt` and available capacity/uncertainty fields with each value.

Poll every **five minutes** initially, with bounded rolling 48-hour queries,
an overlapping update cursor, a daily trailing-month sweep and occasional
historical sweeps partitioned to the provider's maximum date-window size.
Capacity/model revisions can affect old estimates. Update filters expose
current updated records, not a complete revision-event history; only our own
append-only captures retain successive observed values. Label the earliest
capture **first observed**, because polling can miss intermediate releases.
Store request/receipt times and the original response even when the provider
does not supply an exact publication time. Respect 429/Retry-After and keep
concurrency one; a production rate policy check remains part of the pilot.

### Elexon and forecast vintages

A small Insights demand-outturn request succeeded without an API key. This
checks access, not complete endpoint semantics or query filtering. Before
production, verify parameters and publication fields against the current
[Insights API documentation](https://bmrs.elexon.co.uk/api-documentation/endpoint).

- Capture initial national demand from INDO/demand-outturn with its release
  fields and later revisions. Keep the provider's demand definition; total
  generation, settlement demand and underlying demand are not interchangeable.
- Capture **FUELINST**, the five-minute fuel-type series, using the dataset
  endpoint and overlapping publication windows. Do not substitute a differently
  aggregated generation series merely because it is easier to fetch.
- Capture national/transmission demand forecast publications, including NDF/
  TSDF history/evolution where supplied, retaining both forecast valid time and
  bulletin/publication time. Overlap recent windows and deduplicate exact
  versions; never retain only the latest prediction for a valid interval.
- Start with five-minute polling and one request at a time, then tune based on
  documented cadence, latency, response sizes and rate limits. A slower daily
  reconciliation catches late revisions but cannot recreate missed vintages.

Elexon's [BMRS data licence](https://www.elexon.co.uk/bsc/data/balancing-mechanism-reporting-agent/copyright-licence-bmrs-data/)
allows reuse under its conditions, including attribution: “Contains BMRS data
© Elexon Limited copyright and database right [year].” Retain the required
link/conditions with the data rather than labelling it generically CC BY.

### Forecast availability

Monitor public STAC/catalogue/object manifests at a conservative cadence and
record provider run/valid times, source version, object modification metadata,
first seen and actual receipt times. If a forecast is backfilled, preserve that
fact. A run's nominal initialisation time is not its release time. Existing
NWP `archived_at` values can inform provenance but must not be reinterpreted as
first-release timestamps. No extra weather payload duplication is needed just
to start collecting availability metadata.

Use compressed raw responses plus revision-preserving Parquet facts and receipt
events. Initial national-only live traffic should be small relative to weather
archives, but set a **25 GiB initial cap** and measure before increasing scope.
No live collection daemon or external notification has been installed.

## Storage and acquisition-time estimates

All sizes below use binary GiB/TiB except explicitly labelled provider bytes/MB.
The formula is `times × cells × variables × levels × bytes_per_value`.
Calendar counts include leap years; see
[calculation outputs](diagnostics/size-estimates-2026-12-20.json).

| Dataset | Calculation / measured basis | Planning size |
|---|---|---|
| ERA5 single levels | 227,496 hours through Dec 14 × 65×89 cells × 33 × 4 bytes | **161.79 GiB** decoded; pilot-extrapolated native **82.50 GiB**, provision roughly **70–110 GiB** before margin |
| ERA5 pressure levels | Same hours/cells × 6 variables × 8 levels × 4 bytes | **235.33 GiB** decoded; pilot-extrapolated native **118.76 GiB**, provision roughly **105–145 GiB** before margin |
| ERA5 static fields | Eight one-time fields on the same grid | Well below 1 MiB of decoded values; negligible relative to hourly data |
| CAMS | 736,320 intervals in 2005–2025 × at most 121×116 cells × 8 components | **308.01 GiB** decoded float32; 77.00 GiB if one-byte packed before compression; actual file encoding unmeasured. **Reserve 320 GiB for native data** until a pilot calibrates it |
| OCF UK PV | Complete pinned remote manifest | **5.82 GiB** upstream files; allow **15 GiB** including staging/optional representation |
| Existing main ENS table | Active Delta manifest | **384.65 GiB already present**; zero new bytes unless an approved copy/supplement is necessary |
| Live archives | National-only initial scope | Initial **25 GiB cap**, revisit using observed growth |

Decoded value counts exclude modest metadata/coordinate/container overhead and
can shrink with lossless compression. Raw GRIB projections from one hour are
not bounds: packing and missing masks vary. CAMS's uint8 figure is a scenario,
not an assertion that every delivered NetCDF uses that dtype. Reserve space
for raw and standardised copies **together**, plus failed partials and conversion
buffers. Do not reserve the full decoded weather history on the 150 GiB SSD.

Suggested initial HDD envelope within the 3 TiB cap:

| Allocation | Ceiling |
|---|---:|
| ERA5 + CAMS + PV, raw and selected standardised representations | 1.25 TiB |
| Conditional ENS native-grid supplements or approved independent copy | 0.50 TiB |
| Live history, manifests, staging and bounded quarantine | 0.25 TiB |
| Unallocated headroom | 1.00 TiB |

A clean GB ENS subset with 51 members, 25 three-hourly steps to 72 h, 14 fields
and roughly 49×47 cells across the current daily history is about **346 GiB
float32 before compression**. This illustrates why a 0.5 TiB conditional
allocation is plausible, not a specified acquisition: grid/field selection and
source chunk transfer could change it significantly. More cycles, longer leads
or the larger ERA5 domain multiply that size quickly.

Use the SSD as a bounded working/cache area, initially perhaps 25–50 GiB, with
150 GiB an absolute project cap. In addition to project caps, propose filesystem
free-space reserves of 1 TiB on the HDD and 100 GiB on the SSD so other projects
are protected. Existing writers can change headroom while we run. Verify UUID,
mount presence and free space before every new acquisition and during transfer.

### Time is queue-limited, not just byte-limited

No sustained connection benchmark was performed. At a sustained 20/100/300
Mbit/s, transferring 1 TiB alone takes approximately **5.09 / 1.02 / 0.34 days**.
Compression, provider queues, retries, per-object latency, USB contention and
conversion can dominate. The tiny successful probes cannot establish those rates.

Monthly CDS requests for 26 years give about **624 jobs for SL and PL together**.
With sequential operation, mean complete job times of 5 min / 30 min / 2 h imply
about **2.2 / 13 / 52 days**, before CAMS, retries and reconciliation. These are
scenario calculations, not forecasts or service promises. If monthly jobs take
4.5 hours on average, the same work takes about 117 days. A 24–48-hour measured
pilot is needed to set a credible completion estimate and choose chunk sizes.

CAMS has 252 monthly periods. That could be 252 multi-component retrievals or
up to 2,016 separate component/sky requests, depending on current service
behaviour and practical response size. Verify combination support and timing
with ADS before projecting its schedule. Share the Copernicus coordinator;
do not conceal queue time by counting several prohibited parallel workers.

## What should run over Christmas, after review

| Independent lane | Initial work | Suggested concurrency |
|---|---|---|
| Irreplaceable live receipts | PV_Live, INDO, FUELINST, forecast vintages/availability | One bounded request stream per provider, small polling windows |
| Public PV snapshot | All 263 files at the pinned HF revision, checksums and native layout | Start with 1–2 transfers; finish early |
| Copernicus coordinator | ERA5 SL + static; ERA5 PL after pilot confirmation; CAMS after ADS setup | **One active request across products**; alternate batches according to measured latency and priority |
| Optional ARCO pilot | One official ECMWF spatial tile and equivalence check | Sequential, bounded; promote only after review of measured benefit |
| Optional NWP supplement | Only approved gaps/native fields/additional cycles | One low-I/O worker; defer until reuse/provenance decision |

Prioritise a complete useful slice (for example recent overlapping years across
SL, PL and CAMS), then extend backwards to 2001/2005, rather than waiting for an
entire single field's history before anything else becomes usable. All requested
years remain in the durable queue. A practical ordering is static + recent
2016 onward SL, matched PL/CAMS batches, then older history; final ordering is a
configurable policy, not a reason to drop the 2001 start date.

Use systemd user services/timers with lingering, absolute interpreter paths,
durable queue state and a mount-aware pause/retry loop. They must continue
without Codex, SSH, the laptop or ChatGPT quota. The
[worker contract](catalogue-design.md#worker-contract-before-unattended-operation)
covers atomic files, checksums, retries, UUID guards, space reservations,
idempotency, recovery and logs. Diagnostic scripts are **not** production
downloaders. Existing NWP services already running on the machine should remain
independent and unchanged.

## Before Jack leaves

1. **Review and approve the acquisition scope and next implementation phase.**
   No bulk download or new timer has been enabled. The proposed 33 SL fields,
   eight PL levels, GB CAMS box/version and budget allocation are recorded in
   configuration for a concrete review.
2. **Establish ADS credentials and accept CAMS terms.** CDS and HF are already
   verified. Keep the credential outside this repository; then run the small
   CAMS pilot and confirm full-GB mask/scaling/version availability.
3. **Resolve the ENS reuse boundary.** Confirm permission and provenance for
   the H3/transformed archives, or choose an independent public native-grid
   subset. This determines whether most of the existing 385 GiB can save work.
4. **Allow time for implementation and a short unattended trial.** Exercise
   restart/resume, provider job reconnection, wrong/absent mounts, budget limits,
   malformed responses and duplicate task execution. Check systemd after a
   controlled reboot, including USB disk mounting and any login/unlock needs.
   These checks have not yet been performed on a production worker.
5. **Keep the workstation, disk and network available.** Confirm power/suspend
   and automatic mount behaviour for the holiday. Choose a status/alert method
   if wanted; no external messages or alert integrations are configured.

Unresolved empirical questions are narrow: sustained monthly queue times,
actual CAMS regional compression/masks, official ARCO tile speed/equivalence,
and permission/grid lineage for transformed local ENS. They do not prevent
preparing the independent infrastructure, but should not be replaced by assumed
answers before a large unattended run.

## Continuing from a fresh session

Start with [README](../README.md), [AGENTS](../AGENTS.md), this assessment and the
[catalogue design](catalogue-design.md). Read the machine-readable records and
diagnostic evidence before repeating inspections. Use the isolated environment
and lockfile; do not activate another project's environment. Recheck mutable
provider forms, storage headroom and mount identity before implementing workers.
The assessment authorises no subsequent bulk run by itself: record Jack's
approval and any changed scope as a dated decision, then keep the catalogue and
runbook current as acquisition progresses.
