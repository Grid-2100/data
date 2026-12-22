# Grid 2100 data catalogue and storage design

Original design, 20 December 2026. See [operations](operations.md) for deployed
paths, enabled services and current limitations. See the [assessment](data-acquisition-plan-2026-12-20.md) for evidence
and the [example configuration](../config/storage.example.toml) for budgets.

## Durable records

Use three small, complementary layers; no catalogue server is needed.

1. **Dataset descriptors in Git:** [datasets.json](../catalogue/datasets.json),
   validated against [dataset.schema.json](../catalogue/dataset.schema.json).
   One record describes one provider product, version, processing stage and
   geographical selection. It records licence, attribution, source, grid, units,
   temporal semantics and known limitations. A proposed dataset is not available
   data. An external reuse candidate is not an approved dependency.
2. **Artifact and receipt manifests alongside the data:** append-only JSONL
   events, with compacted Parquet indexes for querying with Polars. These record
   every completed file or Icechunk snapshot, acquisition and validation event,
   and coverage/gaps. Large per-file manifests stay out of Git; descriptors link
   to them using a configured root plus relative path. A manifest checkpoint and
   its checksum make an inventory reproducible.
3. **Acquisition state in local SQLite:** a small operational queue, reservations,
   provider job IDs, retry state and leases. SQLite is in the Python standard
   library and is not an analytical dependency. Completed artifacts and manifests
   must be sufficient to reconstruct the queue; the database is not the only
   record of what was acquired. Keep it on the root SSD, not a removable drive or
   network filesystem. No DuckDB, pandas or orchestration platform is required.

`datasets.json` is an initial register, not an assertion that every listed field
has already been downloaded or validated. Unknown units and publication times
remain null or explicitly unverified. Promote a candidate to `available` only
after its provenance, coverage, licence and artifact validation pass.

## Directory layout

All roots are configurable. Paths under existing projects appear only in
inspection/provenance records, never in operational Grid 2100 configuration.

```text
~/dev/grid-2100/                         # small, version-controlled material
  AGENTS.md
  README.md
  docs/                                 # decisions, runbooks, assessment evidence
  catalogue/                            # dataset descriptors and schemas
  config/                               # examples; no credentials
  scripts/                              # diagnostics initially; workers later
  pyproject.toml
  uv.lock

/mnt/wd_18tb/data/grid-2100/              # archive_root; 3 TiB total cap
  raw/
    ecmwf/era5-single-levels/<edition>/<selection>/year=2001/month=01/
    ecmwf/era5-pressure-levels/<edition>/<selection>/year=2001/month=01/
    ecmwf/era5-static/<edition>/<selection>/
    cams/solar-radiation/4.6_rev2/gb_large/2005/01.zip
    ocf/uk-pv/<hf-commit>/                # preserve upstream relative filenames
    electricity/live/<feed>/YYYY/MM/DD/
    electricity/history/<snapshot-date>/{index,neso,gp9,pvlive,elexon,octopus,lccc}/
    gas/history/<snapshot-date>/ons/sap/
    calendar/history/<snapshot-date>/{neso,oxford}/
    forecast-availability/<provider>/receipt_date=YYYY-MM-DD/
  standardised/
    era5/<selection>/<conversion-version>.icechunk/
    cams/4.6_rev2/gb_large.icechunk/
    uk-pv/<hf-commit>/<conversion-version>/  # Parquet
    electricity/live/<feed>/YYYY/MM/DD.parquet
    electricity/history/<snapshot-date>/{neso,gp9,pvlive,elexon,octopus,lccc}/
    gas/history/<snapshot-date>/ons/sap/
    calendar/history/<snapshot-date>/{neso,oxford}/
    nwp/<provider>/<product>/<grid>/<version>.icechunk/
  derived/                              # transformations with explicit parents
  experiments/                          # no experiments created in this phase
  manifests/<dataset-id>/                # receipts, assets, coverage, validation
  staging/<dataset-id>/<request-id>/      # same filesystem as destination
  quarantine/                           # capped; failed validation, never available

/mnt/data/grid-2100/                     # working_root; 150 GiB total cap
  cache/                                # disposable, bounded, with eviction
  working/                              # active conversion tiles, bounded

~/.local/state/grid-2100/                # independent of removable archive
  acquisition.sqlite
  health.json
  locks/
~/.config/grid-2100/                     # mode 0700; secret files mode 0600
  storage.toml
  adsapirc
  credentials/                          # only if needed by unattended services
```

`<selection>` is a stable identifier for the actual bounds, grid, variables and
levels, with the complete canonical request retained in the manifest. Use a
digest of that request to distinguish different selections. An upstream GRIB or
NetCDF file belongs in `raw`; a provider's own ready-made Zarr snapshot can also
be raw. A regional crop or format/unit conversion is `standardised`. An H3
regridding, aggregation, irradiance conversion or physical estimate is a derived
representation with its parents and algorithm recorded; do not describe it as
the original native provider grid. The first catalogue marks the existing H3
ENS table as `derived` and an unapproved external candidate.

Use separate ERA5T and final editions, retaining revision relationships. Do not
silently overwrite provisional values. Share constant coordinate arrays within
a store when appropriate, but retain native grid definitions and CRS. A virtual
Icechunk reference to a remote object is an access mechanism, not a durable
local archive: record that distinction and the upstream object/version risk.

Use xarray-compatible, CF-described dimensions and coordinates in the proposed
Icechunk/Zarr weather stores: `time, latitude, longitude` for reanalysis, with a
pressure-level axis where needed; `init_time, member, lead_time` plus native
spatial axes for forecasts. Preserve rotated/unstructured grids as such rather
than forcing a latitude/longitude raster. Choose and benchmark chunks for both
regional historical access and individual-run/member maps; avoid one global
spatial chunk per hour. Use Polars and Parquet for tabular series, metadata,
quality flags and manifest indexes. The deployed stores use Icechunk with Zarr dimension names.

## Artifact, coverage and validation fields

Each artifact record should include:

- `dataset_id`, artifact ID, processing stage, provider revision, source URL,
  source object/version/ETag, canonical request and request digest.
- Configured root name, relative path, format, byte count, checksum algorithm and
  checksum. Compute checksums while streaming once; an S3 ETag is not generally a
  content checksum. For HF LFS objects verify the published SHA-256 when supplied.
- Start/end receipt timestamps, provider request/job ID, successful completion
  timestamp, selected HTTP metadata and validation result. Exclude credentials,
  cookies, signed download URLs and authorization headers.
- Spatial selection and **actual** returned coordinates/grid, variable/level
  coverage, valid times, initialisations, leads and members; expected versus
  observed counts; missing intervals and missing values distinguished from one
  another. Store the actual provider member ID, control/perturbed role and any
  ordinal storage slot separately. MOGREPS needs `realization(init_time, slot)`.
- A compact validation summary and links to detailed checks: successful decode,
  expected dimensions/fields, finite values where applicable, fill/mask handling,
  units, plausible ranges, interval boundaries and relevant consistency checks.
  Legitimate sea/land masks and missing lead-zero accumulated fields are not
  corruption. No blanket conversion of missing data to zero.
- Parent artifact IDs and transformation version for every standardised/derived
  artifact, including software lock/commit, conversion rules and numerical
  precision. Keep original provider data when practical within the budget.

For a mutable live API, retain compressed response bodies and a separate receipt
event for each successful observation. Identical response bodies may share one
content object, but preserve the sequence of checks and failures. Facts use a
natural observation key plus revision identity; do not upsert away older values.
Provider metadata responses alone do not prove that all advertised weather data
exist: catalogue advertised coverage separately from verified local coverage.

## Four clocks, intervals and availability

Store UTC timestamps with explicit semantics, plus original provider labels.

| Field | Meaning | If unknown |
|---|---|---|
| `valid_time`, `interval_start`, `interval_end` | Time of observation/forecast validity, and bounds of any integration/average | Do not invent interval bounds from filename alone |
| `forecast_reference_time`, `issued_at` | Model initialisation and/or forecast bulletin issue time, separately if both exist | Null for observations; retain ERA5 GRIB reference time without claiming it is operational availability |
| `provider_published_at`, `provider_updated_at` | Time the provider says this version became public/was updated | Null; an object modification timestamp is labelled as such |
| `received_at` | Actual time Grid 2100 received these bytes | Measured locally in UTC; never backdated to valid time |

Also record `first_observed_at`, request start/end and validation completion.
Historical downloads received today do not establish what was available to a
forecaster years ago. Existing file modification times and archive commit times
are not publication times. Reanalysis and revised electricity estimates are
retrospective products; future experiments need an explicit availability policy
and training/evaluation design, rather than a blanket join on valid time.

For GB electricity, retain settlement date and settlement period alongside UTC
intervals. Daylight-saving days can have 46 or 50 half-hours. Do not force 48
periods or interpret local clock labels as UTC. PV_Live's first observation by
our collector is called **first observed**, not a guaranteed provider first
release. Preserve all later observed revisions.

## Worker contract before unattended operation

This is a specification for the next phase, not a claim that the diagnostic
scripts implement production acquisition.

1. **Guard the destination before every write.** Check the mountpoint is mounted,
   its filesystem UUID matches configuration, and the destination belongs to that
   filesystem. Never create an absent mountpoint or fall back to a root path.
   Open/anchor destination directories on the verified filesystem so a mount
   disappearing between a check and a write cannot redirect path resolution to
   the underlying root directory. Treat I/O errors or identity changes as a
   paused dependency, close handles, and recheck before resuming. Test ordinary
   unmount, lazy unmount and reboot behaviour safely before leaving workers on.
2. **Reserve space before starting.** Include existing committed bytes, partials,
   conversions, caches and concurrent reservations in the project cap; also
   enforce filesystem free-space reserves. Reserve an upper bound for outputs
   and intermediates, check `statvfs` periodically, and stop at either limit.
   Pause if other projects consume the reserve. Do not put downloads in `/tmp`.
3. **Make requests idempotent.** Identify a task by provider, pinned version and
   canonical selection. Persist provider job ID immediately, reconnect to that
   job after interruption, and check the artifact manifest before submitting.
   A moving `latest` is resolved to a recorded revision. Deduplicate only after
   proving source, version, selection and representation equivalence.
4. **Bound retries and resources.** One active Copernicus request across CDS/ADS
   initially, small independent HF/live workers, strict connection/read deadlines
   and bounded memory/chunk buffers. Honour `Retry-After`; use jittered exponential
   backoff with a maximum delay and attempt count for transient failures. Pause
   for invalid credentials, licence refusals and invalid requests instead of
   retrying them. Avoid stacking application and library retry loops.
5. **Complete atomically.** Stream to a capped `.part` on the destination
   filesystem, verify size/checksum and decode/coverage, flush and `fsync`, rename
   atomically, then record completion. Recover the crash window between rename
   and manifest commit by revalidating the artifact. Resume HTTP ranges only when
   supported and the object version/validator still matches; otherwise restart
   that bounded object. NetCDF/GRIB archives are validated before extraction.
6. **Bound mutable-store writes.** One writer per Icechunk repository. Commit a
   completed, validated tile/batch to a named snapshot; readers pin snapshots.
   Failed/uncommitted objects count against storage and require deliberate,
   tested cleanup. Do not run garbage collection on any existing project store.
7. **Survive logout and reboot.** Use independent systemd user services/timers,
   absolute executable/configuration paths, restart policy, per-worker locks and
   persistent scheduled catch-up. User lingering is already enabled. Workers
   still verify mounts themselves after every restart; unit ordering alone is
   insufficient. Supply credentials from protected files/systemd credentials,
   not the current SSH shell. No reliance on Codex or a laptop session.
8. **Make failures visible.** Structured, rotated logs; daily progress totals and
   `health.json` with oldest pending task, last receipt, retry reason, bytes and
   disk headroom. Expose a local status command. Any optional external alert
   destination requires Jack's instruction; none has been configured or used.

Before a long run, test termination during download, reconnecting to a queued
provider job, duplicate execution, a corrupt/truncated response, budget
exhaustion, unavailable/wrong mounts and a controlled reboot. These tests are
necessary for the worker implementation, unlike broad tests for prose changes.

## Provenance and redistribution

For each new weather ingestion, follow the snapshot's `_ingest` marker to
the relative manifest path. A single direct download has a request and
receipt. Each CAMS month has one full-area ADS selection, job ID, provider ZIP,
checksum and Icechunk commit. ERA5 ARCO lists each object, including
independent SST mask evidence. Keep original receipt times on reuse.
The manifests and store attributes include the product version, catalogue
identifier, source links, licence, attribution and redistribution conditions.

The [ADS gridded CAMS catalogue](https://ads.atmosphere.copernicus.eu/api/catalogue/v1/collections/cams-gridded-solar-radiation)
and CDS [single-level](https://cds.climate.copernicus.eu/api/catalogue/v1/collections/reanalysis-era5-single-levels)
and [pressure-level](https://cds.climate.copernicus.eu/api/catalogue/v1/collections/reanalysis-era5-pressure-levels)
records list [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
Redistribution is possible with conditions. Preserve provider credit,
citations and the licence link, identify the subset and transformations,
and check any third-party rights and applicable terms before release.
`source_cooperative` records release review status separately. Public access
and an upstream licence do not grant operational approval to publish.
Check gated UK PV terms separately.

## Publication and future shared storage

No publication is authorised in this phase. Keep licence/attribution and derived
licence obligations with each product; do not assume a public bucket means
unrestricted redistribution. Later shared storage can use the same provider/
product/version layout with registered immutable assets. Migration of existing
projects, symlinks or ownership is a separate approved task, not a side effect of
the Grid 2100 acquisition. Backups are separate from this single-disk archive;
reproducible upstream retrieval is useful but does not replace a backup for
irreplaceable receipt/revision history.
