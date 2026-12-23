# Unattended acquisition and recovery

Deployed 20 December 2026. This supersedes the pre-implementation status in the
original acquisition assessment. The authorised acquisitions include ERA5, CAMS GB,
the pinned public OCF UK PV snapshot and public GB electricity data. ENS reuse remains on hold.
See the [adversarial reviews and recovery checks](downloader-review-2026-12-20.md).

## Running work

Status checked 22 December 2026. Use the status command below for live progress.

| Lane | Work | Deployment status |
| --- | --- | --- |
| Electricity live | PV_Live national, INDO, FUELINST, NDF, TSDF | Five-minute timer from 22 December. |
| Electricity history | NESO demand and GSP geography, Elexon GP9, Sheffield Solar estimates and capacity | [Fixed snapshot and coverage notes](datasets/electricity/README.md). |
| ERA5 | 360 ECMWF ARCO tiles; 624 monthly CDS selections and one static selection | Running on `gb_large`. All three original GRIBs reused. See [SST masks](datasets/era5/README.md#sea-surface-temperature-over-land). |
| PV | 263 pinned Hugging Face files | Complete: 6,249,299,834 bytes (5.82 GiB). |
| CAMS pilot | June 2025, small Shetland box, all eight radiation fields | Validated and saved separately. |
| CAMS GB | 252 months, January 2005 through December 2025 | Full `gb_large` monthly downloads restarted on 21 December. See [known gaps](datasets/cams/README.md#known-gaps-in-the-original-central-selection). |
| EUMETView | Five rendered Meteosat layers | [History and current frames](datasets/satellite/README.md) under a separate five-minute user timer. |

The ERA5 queue covers 2001-01-01 through **2026-12-14 23:00 UTC**, a fixed initial
backfill cutoff. It does not yet add new days or reconcile later ERA5T revisions.
The array time axis extends through 2026-12-31; allocated coordinates do not mean
data are available. Read coverage metadata before using any window. January 2016
single- and pressure-level requests have early priority to exercise both full
monthly conversion paths, then ARCO history runs ahead of remaining CDS months.

CAMS and ERA5 run under separate user services. They serialise CDS, ADS and
direct ARCO transfers with a shared file lock and check both accounts before
new jobs. Fully cached ARCO tiles replay locally using the pinned grid and
verified receipts. On a cache miss the worker acquires the lock and checks
the live metadata and coordinates before mixing in newly acquired fields. Local conversion can proceed as the other service downloads. A worker
waiting for `copernicus.lock` can have an older heartbeat. Check the other
service before assuming a stall. A job still queued after an hour yields the
lock and reconnects on a later timer tick. Rate-limit delays persist in SQLite.
PV has its own worker. CDS
preparation/queues dominate completion time: allow days to weeks for 624 monthly
requests. Pilot timing is not a reliable full-history ETA; use completed monthly
durations to refine it. No requester-pays storage, paid APIs or cloud compute are
permitted. Workstation ingress uses Jack's unmetered 1 Gbps BT connection.

## Source routing

ECMWF's geographically chunked ARCO store supplies 18 single-level fields for
2001–2025: `t2m,d2m,skt,u10,v10,u100,v100,fg10,tcc,sp,msl,blh,tp,sst,sshf,slhf,ssrd,fdir`.
The other 15 single-level fields, all 2026 single-level data, all six pressure
variables at eight levels, and static fields use CDS GRIB. Selections are in
`config/acquisition-plan.json`; actual source receipts are recorded per task.

The [ARCO pilot](diagnostics/arco-pilot-2026-12-20.json) compared temperature,
solar radiation and precipitation with the earlier CDS sample. Temperature
differed by 0.000092 K; solar radiation matched exactly. Both precipitation
samples were zero, so this does not validate nonzero accumulation values.
Decoded coordinates increase from -90 to 90 latitude and -180 to 179.75 longitude;
stale GRIB orientation attributes were not used for region selection.

ARCO source chunks are `(67584 hours, 4 latitude, 4 longitude)`. The worker gathers
bounded spatial tiles and rechunks for experiments, retaining source objects,
ETags and checksums. This cache is a regional subset, **not** a complete standalone
global Zarr archive. Use the standardised Icechunk dataset. ARCO lacks reliable
`expver`, forecast reference and historical publication times; these remain
unknown. CDS retains GRIB `expver`, reference time and start/end steps. Neither
route establishes operational weather availability in a historical experiment.

Google ARCO provides five small SST mask checks in `raw/ecmwf/era5-sst-mask/`.
The ECMWF store supplies the regional weather values. No existing ENS archive has been adopted.

## Permanent layout and catalogue

Paths below are relative to `/mnt/wd_18tb/data/grid-2100`:

```text
raw/
  eumetsat/eumetview/gb_large/<layer>/YYYY/MM/DD/HHMM.jpg
  ecmwf/era5/{single,pressure,static}/YEAR/MONTH/<task-id>.grib
  ecmwf/era5-arco/assessment-2026-12-20/  # selected original objects
  electricity/live/<feed>/YYYY/MM/DD/<time>.{json,csv}.gz
  electricity/history/<snapshot-date>/{index,neso,gp9,pvlive,elexon,octopus,lccc}/
  gas/history/<snapshot-date>/ons/sap/
  calendar/history/<snapshot-date>/{neso,oxford}/
  ocf/uk-pv/02f17566e1b1a56dc8fd25cfabec67f065066e07/
  cams/solar-radiation/4.6_rev2/gb_large/YEAR/MM.zip  # direct monthly download
  cams/solar-radiation/4.6_rev2/pilot-shetland-2025-06/provider-response.zip
standardised/
  electricity/live/<feed>/YYYY/MM/DD.parquet
  electricity/history/<snapshot-date>/neso/demand/YEAR.parquet
  electricity/history/<snapshot-date>/neso/frequency/YYYY/MM.parquet
  electricity/history/<snapshot-date>/elexon/freq/YYYY/MM/DD.parquet
  electricity/history/<snapshot-date>/elexon/{mid,system-prices}/YYYY/MM/DD.parquet
  electricity/history/<snapshot-date>/octopus/<product>/<region>/YYYY/MM.parquet
  electricity/history/<snapshot-date>/octopus/products/<product>.parquet
  electricity/history/<snapshot-date>/lccc/imrp/<offset>.parquet
  gas/history/<snapshot-date>/ons/sap/<edition>.parquet
  calendar/history/<snapshot-date>/neso/school-holidays/<school-year>.parquet
  calendar/history/<snapshot-date>/oxford/covid-gb-v1.parquet
  electricity/history/<snapshot-date>/gp9/<flow-year>/YYYYMM.parquet
  electricity/history/<snapshot-date>/pvlive/{gsp,pes}/<id>/YEAR.parquet
  electricity/history/<snapshot-date>/pvlive/capacity/<release>.parquet
  era5/gb_large/{single-levels,pressure-levels,static}.icechunk/
  cams/4.6_rev2/gb_large.icechunk/
  cams/4.6_rev2/pilot-shetland-2025-06.icechunk/
manifests/
  eumetsat/eumetview/gb_large/<layer>/YYYY/MM/DD.json
  electricity/{live,history}/
  {gas,calendar}/history/
  era5/<task-id>.json
  uk-pv/<task-id>.json
  uk-pv/receipts/<task-id>.json
  cams/gb_large/<task-id>.json
  cams/pilot-shetland-2025-06.json
```

Stores are created on first ingestion; a planned path is not availability.
Raw and standardised datasets have separate catalogue records with provenance
links. Detailed coverage lives with each dataset, not in continually rewritten
Git files. The SSD working root is configured but currently unused.

PV retains provider Parquet, CSV and documentation unchanged. Every Parquet was
fully decoded in bounded batches; LFS files were checked against provider SHA-256.
Bad-data flags and known month-boundary gaps remain intact. Thirty-minute values
are interval energy in Wh (mean W = value × 2). The card describes five-minute
values as scaled instantaneous samples (W = value × 12), not integrated energy.

## Icechunk layout and access

| Dataset | Coordinates | Chunks per variable |
| --- | --- | --- |
| ERA5 single levels | Hourly UTC; ascending latitude 49…61.5, longitude -10…3.5, 51 × 55 at 0.25° | `(168, 32, 32)` |
| ERA5 pressure levels | Same, with 1000, 975, 950, 925, 900, 850, 700, 500 hPa | `(168, 1, 32, 32)` |
| Static | Same latitude/longitude | Spatial tiles |
| CAMS GB | 736,320 UTC interval ends, 125 × 135 centres at 0.1° | `(192, 32, 32)`, two days per time chunk |
| CAMS pilot | 15-minute interval ends, 14 × 16 grid | `(192, 32, 32)` (two days per time chunk) |

Weather layout 2 uses [bounded float32 rounding for hourly ERA5](datasets/era5/README.md#precision-of-standardised-data)
and [lossless uint8 packing for CAMS](datasets/cams/README.md#packed-storage).
Both use Blosc Zstd level 3 with bitshuffle. See the [measured sizes and snapshot IDs](precision-upgrade.md). The static ERA5 fields and
diagnostic Shetland pilot retain their original encoding. A full ERA5
chunk is about 0.66 MiB uncompressed. Weekly chunks support multi-day context and
42-hour targets; spatial tiles support regional reads, and individual pressure
chunks avoid reading all eight levels. No normalisation, resampling, data split
or experiment feature selection is baked in. Dense ERA5 numeric arrays would
occupy about 193 GiB before compression, excluding native sources and metadata;
retain headroom for staging and old snapshots within the 3 TiB cap.

Units remain native. Hourly ERA5 solar energy in J/m² divided by 3600 gives mean
W/m² over its interval. Preserve source interval and sign conventions when deriving
features. CAMS Wh/m² per 15-minute interval multiplied by 4 gives mean W/m².
Do not treat accumulated energy as instantaneous irradiance.

Every production ingestion includes `_ingest/<task-id>`, linked to a manifest. `_coverage/present`
for ERA5 marks field, level where relevant, hour and spatial tile: zero means unacquired;
one means ingested even when a provider value is legitimately NaN. `_provenance`
retains GRIB metadata. Actual receipt times live in manifests; publication times
remain null unless supplied. Never backdate receipt timestamps.

Use a pinned snapshot for reproducibility. The reader refuses unacquired windows:

```python
from grid2100_data.reader import Era5Reader

reader = Era5Reader(
    "/mnt/wd_18tb/data/grid-2100/standardised/era5/gb_large/single-levels.icechunk"
)
print(reader.snapshot_id)  # record in experiment configuration
window = reader.read_window("t2m", "2025-01-01T00:00:00Z", "2025-01-04T00:00:00Z")
# Pressure stores accept pressure_level=850; omit it to read all levels.
```

An unavailable window raises `IncompleteCoverage`. Supply `snapshot_id=...` to
reopen an exact version. Returned numeric data are capped at 512 MiB per read.
Direct Zarr access is possible, but must retain coverage checks. The current
runtime uses Zarr directly and has no pandas/xarray dependency.

ERA5 windows select **valid time labels** in [start, end). For accumulations
and maximum gust the returned interval ends at the valid time. To cover a UTC day
of hourly energy, request labels from 01:00 through the following midnight inclusive.

CAMS windows select **interval starts** in [start, end). This returns all 96
quarters for June 1, with the last interval ending at June 2 midnight.

```python
from grid2100_data.reader import CamsReader

cams = CamsReader("/mnt/wd_18tb/data/grid-2100/standardised/cams/4.6_rev2/gb_large.icechunk")
day = cams.read_window("ghi_all_sky", "2025-06-01", "2025-06-02")
mean_w_m2 = day["values"] * 4
```

The returned `interval_start` and `interval_end` are Unix seconds UTC.
For CAMS, `_coverage/present` has one flag per time. One means all eight
fields were ingested. Provider gaps and masked pixels remain NaN.

## Upgrading old weather stores

Fresh backfills write layout 2 directly. For a regional layout 1 archive,
pause the affected worker **and timer** as described under Operation. Keep
raw files and the original acquisition queue. Run the applicable commands
from the checkout, using the same configuration as the worker.

```bash
.venv/bin/python -B scripts/upgrade_weather.py single
.venv/bin/python -B scripts/upgrade_weather.py pressure
.venv/bin/python -B scripts/upgrade_weather.py cams
```

The default is the configured region. Use `--region NAME` for an inactive
archive. Only one writer may use each repository. The script checks the mount,
reserves space and applies Landlock. A private Icechunk branch stages the
conversion. It reads initialised time chunks, checks new values on read-back
and retains the original coverage, ingest markers and source manifests.
Each CAMS variable has its own restart checkpoint. ERA5 retries an unfinished
store as a unit. The main branch advances only if its previous head still
matches. A rerun after success checks the layout without rewriting it.

After an interruption rerun the same command before restarting the worker.
Check the reported snapshot, the reader and the queue. Pin the root
`precision_upgrade.source_snapshot` for access to the original values.
Historical receipts continue to identify their original ingest snapshots.
Old chunks remain on disk, so the first conversion increases disk usage.
No history expiration or garbage collection is part of this upgrade.

## Configuration and credentials

- Config: `~/.config/grid-2100/storage.toml` (0600), from
  `config/production.example.toml`. `--config PATH` precedes the CLI command.
- Queue: `~/.local/state/grid-2100/acquisition.sqlite`, durable SQLite WAL with
  tasks, dependencies, attempts, provider job IDs and events. This is private
  operational state. Tabular research data stay in Parquet and CSV. Health JSON and locks live nearby.
- CDS: existing `~/.cdsapirc`, unchanged. Its token also authenticated ADS after
  Jack accepted the product terms.
- PV: `~/.config/grid-2100/credentials/hf-token` (0600), securely copied from the
  available token; workers do not depend on an interactive environment variable.
- Units: `~/.config/systemd/user/grid2100-{era5,cams,pv}.{service,timer}`.

Never commit credentials or log signed provider URLs. Use consistent SQLite
backup when preserving queue state; copying only the database during WAL activity
can omit recent job IDs. Preserve manifests and Icechunk snapshots with raw data.
No second physical backup of the archive has been configured.

## Operation

Run from `/home/jack/dev/grid-2100`:

```bash
.venv/bin/grid2100 status
systemctl --user status grid2100-era5.service grid2100-cams.service grid2100-pv.service
journalctl --user -u grid2100-era5.service -u grid2100-cams.service -n 30 --no-pager
systemctl --user list-timers 'grid2100-*'
```

PV being inactive is expected after completion; its timer remains enabled. Pause
both a service and its timer to prevent automatic restart:

```bash
systemctl --user stop grid2100-era5.timer grid2100-era5.service
# Resume without discarding the remote request or completed data:
systemctl --user start grid2100-era5.timer grid2100-era5.service
```

Use `grid2100-cams` in the same commands to pause and resume CAMS.

For planned reboots, finish interactive pilots first. Check live receipts
in the health files. A convenient window is just after the five-minute
power poll completes at :05, :15, :25, :35, :45 or :55 UTC. The next
price poll is then about eight minutes away. A missed poll can lose
first-release observations even when a later fetch covers the same period.
Prefer a time when the Copernicus workers are waiting on known remote
jobs. Avoid submissions in progress, migrations and storage maintenance.
Use a normal shutdown sequence. Confirm that remote access will return
or have local access available.

After startup, check the archive mount, user timers and fresh heartbeats
with the commands above and `scripts/health.py`. The ERA5 and CAMS timers
include a two-minute boot delay. Check both live feeds after their next
scheduled runs. Preserve outstanding provider IDs and let queue recovery
reconnect before intervening.

Network/429/5xx errors receive exponential backoff, jitter and up to six attempts.
A missing object, an incomplete GRIB, a failed provider task or repeated
truncation/checksum failures quarantine the affected task. Other independent
tasks can run. A local ERA5 crop waits until its input is verified.
A corrupt new CAMS ZIP retries within the transfer budget. A failed
committed-file check stops the worker. A confirmed HTTP 404 or 410 on a
saved job or its results quarantines that task and preserves the ID.
Authentication, ambiguous submissions, unexpected schema changes and unclassified
errors block the affected worker. A missing mount or exhausted budget pauses writes.
Both blocked and quarantined tasks appear in `status`. Resolve the cause before
retrying.

Icechunk ingest and recovery both check the mount and require a successful
`syncfs` before reporting completion. A write-back error (`syncfs` returning
`EIO`) blocks that worker because a later successful sync cannot establish
whether the earlier writes reached disk. Check disk health and the filesystem
first. Locate the task's exact snapshot via its commit metadata, check its
`_ingest` marker and verify the retained source checksums. Decode the affected
selection from those sources and compare values, masks, axes, coverage and
timing against the pinned snapshot using its recorded precision policy.
Keep the task blocked if anything is missing or inconsistent. Perform the
same checks before rerunning an interrupted offline migration after an I/O
error. A regular process interruption with healthy storage recovers automatically.

CAMS replay checks the manifest against the original ingest snapshot, including
its store path, layout and validation results. A later migration of the main
branch leaves that original provenance intact. Raw tile receipts retain their
own format version.

```bash
.venv/bin/grid2100 retry TASK_ID
systemctl --user start grid2100-era5.service
```

Retry accepts only blocked or quarantined IDs and preserves the provider job. A previously
verified local file takes priority on restart. For a failed scientific check,
investigate the file, receipt, snapshot and manifest before retrying. Preserve
suspect artifacts separately for investigation. Never delete or replace a
committed source in place. The `--new-request` flag clears the saved job ID
for scheduling and keeps the old ID in the event log. It does not replace an
existing verified local file. Inspect the prior job to avoid duplicate requests. Interrupted
submissions are reconciled with account jobs; ambiguity stops for investigation.

On a fresh installation, review machine-specific config/UUIDs and credentials,
then run the following in the isolated environment.

```bash
python scripts/install_runtime.py
grid2100 seed
grid2100 seed-cams
python scripts/install_runtime.py --enable
```

Seeding is offline and idempotent for the same selections. The default region
is `gb_large`. The [README](../README.md#choose-a-region) explains how to choose
a different box before seeding. Task identities include the name and coordinates.
A worker refuses a queued region that differs from its configuration.

On this workstation, the earlier ERA5 crop remains available separately.
The `inputs` table links ERA5 tasks to verified source files. Superseded
tasks are excluded from scheduling. Do not rerun installation to inspect
this existing deployment.

## EUMETView timer

On the configured Ubuntu workstation use the [satellite worker](../src/grid2100_data/eumetview.py)
with a separate environment so Pillow installation cannot change other
running collectors. The historical and ongoing jobs are the same process.
The timer persists over logout with user lingering enabled.

```bash
UV_PROJECT_ENVIRONMENT=.venv-eumetview uv sync --locked --extra satellite
install -d ~/.config/systemd/user
install -m 644 systemd/grid2100-eumetview.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now grid2100-eumetview.timer
systemctl --user start --no-block grid2100-eumetview.service
```

Stop both satellite units before upgrades. A manual batch runs with
`.venv-eumetview/bin/python -B -m grid2100_data.eumetview`. Each invocation
reserves 512 MiB, checks the archive identity and shared budget, and
limits the work loop to four minutes with one request at a time by default. A
five-minute timer checks for new work. systemd reports `activating`
while a oneshot batch runs. Other workers remain independent.

Use `.venv/bin/python -B scripts/health.py --json` for progress. EUMETView
counts tasks by **layer and UTC day**. Layer counts reflect the last
checkpoint per task. A finished task can include gaps. Inspect the
[daily index](datasets/satellite/README.md#running-archive) for exact slots.
Recent errors appear in `journalctl --user -u grid2100-eumetview.service`.
An upstream cooldown applies across the worker. Provider pauses preserve
partial counts and do not consume the validation retry allowance. Progress
resets that allowance. Five consecutive validation failures without progress
block only the affected day. Inspect the issue,
then use `grid2100 retry TASK_ID`. A pending receipt lets the next run
finish the JPEG rename or index update after interruption. Never remove
a pilot JPEG, pending receipt or index to force a retry.

### EUMETView concurrency trial

An optional 24-hour trial allows two simultaneous map requests. All layers
and the capabilities call share a limit of one start per second. One writer
updates JPEGs and indexes. The limit is our own conservative choice. The
[EUMETView guide](https://user.eumetsat.int/resources/user-guides/eumet-view-user-guide)
describes request size limits without specifying a concurrency allowance.
Data Store and Data Tailor quotas apply to separate services.

Read the local trial record, including its absolute UTC deadline, with

```bash
.venv-eumetview/bin/python -B -m grid2100_data.eumetview_trial status
```

To start a first trial, stop only the EUMETView timer, allow the current
service invocation to finish, then run the following from the checkout.
The start command takes the worker lock and refuses to replace an existing
trial record. Keep the timer running for the duration and afterwards.

```bash
.venv-eumetview/bin/python -B -m grid2100_data.eumetview_trial start
systemctl --user start grid2100-eumetview.timer
systemctl --user start --no-block grid2100-eumetview.service
```

The worker checks the deadline before each request. Outstanding transfers
can finish. Subsequent batches revert to serial automatically. HTTP 429,
401 or 403 ends parallelism early. On HTTP 5xx or other errors with
`Retry-After`, the worker pauses then uses serial batches for at least
ten minutes before trying parallelism again within the original window.
The longest requested pause across both responses wins. Reboots and
timer restarts preserve the end time and fallback. No account token,
external monitor or additional timer is required.

The private `eumetview-trial.json` in the state directory records request
starts, minimum spacing within batches, overlap count, peak concurrency,
transport outcomes, indexed image slots, gap responses and JPEG bytes.
Statistics checkpoint after each group of up to 48 maps. A crash can
undercount the last group. Use daily indexes for definitive coverage.
The images/hour figure includes downtime and any serial fallback, and
uses a fixed 24-hour denominator once the trial ends. Check the worker
health report for validation errors separately from HTTP errors.

## Electricity timers

The [electricity guide](datasets/electricity/README.md) explains coverage,
revisions and joins. These three workers use public endpoints without keys.
They share mount checks, write confinement, space accounting and the local
SQLite queue with weather. Each worker owns its own lock. Each holds a
reservation while active (512 MiB live, 16 GiB history, 4 GiB frequency). The
public Sheffield API has one request in flight across live and history. The historical worker
waits at least two seconds between successful Sheffield requests and honours
provider cooldowns. Elexon Insights and Elexon settlement files have separate
hosts. A failed live feed leaves the others running.

For a fresh installation, set the verified archive and state paths in
`~/.config/grid-2100/storage.toml`, create both roots and use the isolated
environment. The systemd template expects `~/dev/grid-2100`. The main installer
copies the units. For an electricity-only deployment install the units directly.
Enable user lingering if the workstation must run while logged out.

```bash
install -d ~/.config/systemd/user
install -m 644 systemd/grid2100-power@* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now grid2100-power@live.timer grid2100-power@history.timer grid2100-power@frequency.timer
systemctl --user start --no-block grid2100-power@live.service grid2100-power@history.service grid2100-power@frequency.service
systemctl --user list-timers 'grid2100-power*'
journalctl --user -u grid2100-power@live.service -u grid2100-power@history.service -n 20
.venv/bin/grid2100 status
```

Check `health-power-live` for the UTC time and errors of the last poll.
A persistent calendar timer catches a missed run. Each compressed response
has a request window, receipt time and SHA-256 of the uncompressed bytes.
Pending live conversions replay before the next poll. Failed validation leaves
the response and a manifest for investigation. The daily Parquet is replaced
atomically, so retain or pin a copy for exact replay of an in-progress day.

The history timer runs one batch at startup and resumes one minute after each
batch. It pins its first half-hour cutoff in
`manifests/electricity/history/snapshot.json`. Resource indexes are archived
before expansion. A batch handles at most 90 assets, ending after one GP9 ZIP.
A crash requeues running history tasks under the lane lock. Complete sources
are reverified locally and each converted GP9 month has a checksum checkpoint.
After five failures the item is blocked for inspection and explicit
`grid2100 retry TASK_ID`. A completed snapshot does no further downloads.
It does not discover new settlement releases, boundary changes or corrections.
Use the live queue for progress while a batch is running. Leave the weather
services and their state alone when updating the power workers.

The live poll includes Elexon FREQ and rolling transmission demand. Retain
all samples from each response. A damaged gzip leaves its original bytes
and a failed manifest. Recovery flags that poll as degraded and still
requests current data. A disk read error leaves the pending receipt intact.

The independent `power@frequency` timer checks the queue three minutes after
each batch. It requests the NESO index once per UTC day and archives new
monthly paths, with an initial Elexon backfill through the day before startup.
It does not replace already acquired paths when the catalogue changes.
Check the daily index copies for revisions. The snapshot date in the path
is the discovery date. Read the manifest for the actual receipt time, time
zone evidence and data quality counts. The live and historical Elexon
windows can overlap. Deduplicate on measurement time and retain vintages.
See the [frequency notes](datasets/electricity/README.md#grid-frequency-and-rolling-transmission-demand).

## Price and calendar timers

The [source guide](prices-and-calendars.md) records coverage, clock changes,
licences and caveats. Tabular paths use the existing stage, domain, mode,
snapshot date (history) and source structure. Each acquisition writes native
data under `raw`, Parquet under `standardised` and receipts under `manifests`.
Snapshot dates identify acquisitions. They are separate from delivery dates.
The catalogue is the place to group several sources by topic.

On a configured Linux workstation with the checkout at `~/dev/grid-2100`,
use the following for the initial install. All requests are anonymous.
Do not reinstall to check a running deployment.

```bash
install -d ~/.config/systemd/user
install -m 644 systemd/grid2100-series@* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now grid2100-series@{live,history,reference}.timer
systemctl --user start --no-block grid2100-series@{live,history,reference}.service
```

| Worker | Schedule | Work |
| --- | --- | --- |
| series-live | Every ten minutes at minute 03, 13, … UTC | Today and yesterday for MID (UTC) and system prices (British settlement dates). N2EX every 30 minutes during 08–17 UTC hours, Agile during 14–19 UTC hours. Otherwise every three hours. |
| series-history | Startup and 90 seconds after each batch | Up to 120 historical partitions per invocation, five attempts per failed partition with exponential delay. |
| series-reference | 08:42 and 16:42 on the UTC workstation | Check NESO school release metadata, ONS workbook URLs and LCCC page counts. Verify existing snapshot hashes. Oxford and Agile metadata are pinned. |

For a single invocation use `.venv/bin/python -B -m grid2100_data.series MODE`
with `live`, `history` or `reference`. Avoid invoking a lane concurrently
with its timer. The history worker automatically pins its first cutoff
in `manifests/electricity/history/price-plan.json`. It shares the existing
task queue and explicit `grid2100 retry TASK_ID` mechanism. Live and reference
workers isolate failed feeds and retry on subsequent scheduled checks.
Pending live prices replay independently of today's request windows and
do not advance the fresh check time. Duplicate suppression checks the
manifest, raw digest and daily table schema. A recapture records the previous
manifest in `missing_evidence_for`. Other missing vintages need separate review.
Electricity workers and price workers use the same Elexon lock and
cooldown. All use the existing archive mount and free-space checks.
The new lanes reserve 1 GiB for live and 4 GiB each for history and reference.

The LCCC updater fetches new or growing pages. Historical corrections with
an unchanged row count, in-place workbook corrections under identical URLs,
new tariff codes, and Elexon releases outside the live overlap need explicit
reconciliation. Current reference manifests are listed in
`health-series-reference.json`. Empty windows are recorded in manifests and
can be expected for discontinued tariffs. Completed tasks count validated
requests, including partial coverage.

### Checking the workers

```bash
.venv/bin/python -B scripts/health.py
.venv/bin/python -B scripts/health.py --json
.venv/bin/grid2100 status
systemctl --user list-timers 'grid2100-*'
journalctl --user -u grid2100-series@history.service -n 20 --no-pager
```

The read-only summary reports age in minutes, successful tasks, remaining
pending and running tasks, retries and blocks. Repeat polls have no fixed
task count. A nonzero exit flags errors, blocked tasks, missing or old
heartbeats on known active lanes, or no worker data. Thresholds are local
triage hints. A long Copernicus wait can age a healthy heartbeat. A fresh
heartbeat does not prove new provider data arrived. Check actual dates and
gaps in the manifests. The summary cannot detect an unconfigured lane or
a powered-off workstation from outside. No external monitoring is configured.

## CAMS verification and retirement

A fresh installation and this workstation use the same direct monthly requests.
After acquisition, run the following offline audit to compare all eight packed
arrays with every monthly ZIP. It checks coverage, coordinates, checksums,
receipt and manifest identities, snapshot ancestry, source codes and masks.
Incomplete backfills fail this check. It does not delete anything.

```bash
.venv/bin/python -B -m grid2100_data.verify_cams
```

On 21 December 2026 we stopped CAMS between ADS jobs, backed up the live queue
to `~/.local/state/grid-2100/before-cams-monthly-20261221.sqlite` and moved the
old raw files, stores and manifests under `retired/cams-20261221/` on the
archive disk. Resolve paths in the old manifests relative to that directory.
The original 252 months and 756 planned strip tasks are superseded. The
252 full-area selections retain their task IDs. Each prior result is in
the queue backup and event log. Never restore that entire database over
the live queue because other workers have continued independently.

Jack authorised a one-time local cleanup after validation. The separate
`grid2100-cams-retire.service` waits for every direct month to finish, locks
only CAMS, runs the full audit above and compares all 357 previous source ZIPs
against the matching cells of the new downloads, including native mask codes.
It checks the disk, directory identities and a fixed file inventory. Only the
two retired raw directories and their two Icechunk stores are eligible for
deletion. Keep the old manifests, queue history, new archive and Shetland pilot.
The service runs independently of Codex and resumes after reboot.

Inspect `journalctl --user -u grid2100-cams-retire.service` and
`~/.local/state/grid-2100/cams-retirement-20261221/`. The job writes
`verified.json` before removing any old payloads and `complete.json` after
removal and disk sync. A validation mismatch needs investigation. Do not
force completion or delete either archive to clear an error. This service is
specific to the workstation migration and is excluded from normal installs.

## Disk protection and recovery

The HDD cap is 3 TiB, including raw data, staging, old/uncommitted Icechunk chunks
and caches, with a 1 TiB filesystem free-space floor. The configured SSD cap is
150 GiB with a 100 GiB free-space floor; these workers do not write there. Shared
reservations account for concurrent work: 5 GiB per ERA5 task, 4 GiB per CAMS month and 512 MiB per PV task.
Usage includes all archive files. Automatic Icechunk garbage collection is not
enabled; abandoned chunks count against the cap. Never delete chunks manually.

The worker checks mountpoint, expected filesystem UUID, device and directory
inode before opening the archive and repeats checks during transfers/conversion.
Linux Landlock confines writes to the already opened archive/state directory
inodes, including native library threads. If the disk disappears and its path
falls through to the root filesystem, the kernel denies writes there. This closes
the race in path checks alone. Landlock ABI 3+ is required; the workstation reports
ABI 8. Failure to establish confinement aborts work. No root/kernel settings changed.

Transfers use bounded streaming, validated lengths/checksums, checksum-verified
range resume and atomic completion. A transfer without an upstream digest restarts
the interrupted object. Its provider job and completed files are retained. Icechunk commits are atomic: a killed writer
leaves the previous snapshot readable. Ingestion markers prevent duplicate commits
if the queue update is interrupted. Locks enforce one writer per lane/store.

Systemd restarts failed services after 60 seconds; timers retry every five minutes
and after boot. User lingering is enabled, and both mounts have fstab entries.
Missing storage pauses work until it returns. The workers are independent of SSH,
the laptop and Codex. ERA5 and CAMS each have a 4 GiB RAM limit. PV has a 2 GiB limit.
The worker bootstrap sets four Tokio runtime threads to leave headroom under
the 64-task service limit for native I/O, compression and Zarr workers.

[Recovery evidence](diagnostics/recovery-validation-2026-12-20.json) records tests
for HTTP interruption, range/checksum failures, idempotency, budgets, missing/wrong
mounts, inode path replacement under Landlock, killed Icechunk writers, remote-job
recovery, GRIB conversion and coverage-aware reads. A real SIGKILL of only the
ERA5 worker recovered via systemd using the same saved CDS job ID and completed
the static dataset. No physical reboot or real disk unmount was performed, to
avoid disrupting other projects; boot wiring and simulated unavailability were checked.

## CAMS setup and pilot

ADS setup is complete on this workstation: Jack accepted the gridded product
terms, and the existing CDS token successfully authenticated ADS. No further
credential is needed. For another account/machine, follow the
[ADS API setup](https://ads.atmosphere.copernicus.eu/how-to-api) and accept the
[product terms](https://ads.atmosphere.copernicus.eu/datasets/cams-gridded-solar-radiation).
`scripts/configure_ads.py` supports hidden-input setup of a separate ADS credential
if needed; it is unnecessary here.

The [pilot](diagnostics/cams-pilot-validation-2026-12-20.json) requested June 2025,
`4.6_rev2`, N61.2/W-2.2/S59.8/E-0.6, both sky conditions and four radiation components.
Its 1,766,819-byte ZIP contains eight NetCDF arrays, each 2880 × 14 × 16. Timestamps
run from June 1 00:15 to July 1 00:00 UTC, the ends of 15-minute intervals. Packed
uint8 values have scale 1.2 and fill 255. CF scaling was applied exactly once;
canonical values are float32 Wh/m².

There are 84 permanently masked pixels out of 224, with no intermittently missing
values in this sample. GHI = direct horizontal + diffuse horizontal holds within
one quantisation step (maximum error 1.2000122 Wh/m²) for both skies. All saved
values passed Icechunk read-back equality. Snapshot: `GA6G1Y4DN0DPX1KAFZ1G`.
This northern pilot does not validate all GB pixels or historical versions. The
form advertises 2005–2025, with no 2026 gridded tail. The GB backfill uses the same
edition and stores the native ZIP alongside the separate regional Icechunk
repository. Check [the validation record](diagnostics/cams-gb-2026-12-20.json)
for the first months and known gaps.

## DER registers

The [dataset guide](datasets/der/README.md) lists files, checks and gaps.
Use the existing Grid 2100 environment and verified storage configuration.

```bash
install -d ~/.config/systemd/user
install -m 644 systemd/grid2100-der.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now grid2100-der.timer
systemctl --user start --no-block grid2100-der.service
.venv/bin/python -B scripts/health.py --json
journalctl --user -u grid2100-der.service -n 20
```

The timer checks every 20 minutes. It resumes unfinished tasks and discovers
NESO TEC daily, OpenDataSoft, NGED, REPD and heat pump releases weekly,
other sources monthly and Geofabrik annually. Edition identifiers suppress
repeat transfers. RO and REGO use monthly snapshots of mutable reports.
An in-place correction retaining the same identifier or URL can be missed.
FiT discovery revisits the current and previous calendar years and adds
new historical reports by URL. One file at a time, 8 GiB shared reservation,
15 minutes to start work per batch and 45 minutes total service timeout.
A failed transfer restarts the individual file. Valid files survive retries.
Five failures isolate a task. Fix the cause and use `grid2100 retry TASK_ID`.
Stop only the DER timer and service before code changes.

### Optional DNO logins

Use free access only. Create a separate local file for each available portal
key under `~/.config/grid-2100/`, containing just the token. Use an owner-only
directory and mode 600 on each file. Use a local editor with `umask 077`.
Never paste keys into chat, commands, unit files or Git.

| File | Portal |
| --- | --- |
| `electricitynorthwest.key` | [SP Electricity North West](https://electricitynorthwest.opendatasoft.com/account/) |
| `ukpowernetworks.key` | [UKPN](https://ukpowernetworks.opendatasoft.com/account/) |
| `spenergynetworks.key` | [SP Energy Networks](https://spenergynetworks.opendatasoft.com/account/) |
| `ssen.key` | [SSEN Distribution](https://data.ssen.co.uk/@ssen-distribution/embedded_capacity_register) |

For the first three, use the portal account's API keys section. The
[Explore API](https://help.opendatasoft.com/apis/ods-explore-v2/explore_v2.1.html)
uses an Apikey authorization header. SSEN is a separate service. If the
portal offers a [CKAN API token](https://docs.ckan.org/en/latest/api/index.html),
the adapter sends it via the Authorization header to data-api.ssen.co.uk.
These authenticated paths have only been tested offline. A portal login
may not grant API access. The next timer run picks up local key files and
rechecks queued work. Check the health report and counts after enabling.
