# Grid 2100 data

Our aim is to help electricity system operators reduce the cost and carbon emissions
of operating the grid. We develop and test forecasting ideas in public so that anyone
can understand them, challenge them, improve them and put them to work.

Grid 2100 is Jack Kelly's independent personal research project, separate from Open
Climate Fix and NGED. The first research focus is GB national electricity demand.
This repository provides one of the project’s tools, a pipeline for acquiring,
validating and maintaining reusable research datasets.

## Design aims

- **Use a common GB region.** The default `gb_large` matches the offshore-inclusive
  box in nwp-archivist. Keep native cell centres within **49–61.5° N, 10° W–3.5° E**,
  including the edges. Record the actual footprint, grid and masks. Some regional
  products cover only part of this area. Other regions can be configured below.
- **Archive the highest practical spatial and temporal resolution.** Preserve
  individual forecast members, native units and interval bounds. Keep reusable
  gridded data in Icechunk and suitable tabular data in Parquet. Leave resampling
  and experiment-specific choices to downstream users.
- **Make historical forecasts reproducible.** Pin source versions and snapshots.
  Distinguish valid time, issue time, publication time and local receipt time.
  Leave unknowns explicit. Record observations about data quality in the dataset
  READMEs, with links to evidence and advice for users.
- **Keep archives current.** Aim to use one resumable process for backfills,
  newly released data and revisions. Isolate failed tasks where safe, keep gaps
  visible, respect provider limits and pause writes when storage is unsafe.
  The live electricity timer preserves observed revisions. Historical backfills
  currently use fixed selections.
- **Make the tools easy to run independently.** Aim for small, testable Python
  commands, per-provider setup, configurable paths and optional scheduling.
  The current systemd installation is specific to Jack's workstation.
- **Plan for reuse.** The code uses the [MIT licence](LICENSE), copyright Jack Kelly. Dataset licences and
  attribution remain separate. We plan to expose gridded data as versioned Icechunk
  snapshots on Source Cooperative, following the example of [Dynamical](https://dynamical.org/).
  Each release needs a redistribution review. Publication is disabled.

## Choose a region

<img src="docs/gb_large.png" alt="The gb_large crop spans 49 to 61.5 degrees north and 10 degrees west to 3.5 degrees east, covering Great Britain, Shetland and adjacent seas. All checked wind site agreement polygons are inside." width="660">

The green boundary contains all 130 wind site agreement features checked
on 21 December 2026. Norfolk Vanguard East comes closest, about 24 km
inside the eastern edge. See the [offshore coverage check](docs/offshore-wind.md)
for the sources, map credits and planning limitations. CAMS can mask offshore
cells even inside this box.

Omit `region` to use `gb_large`. For another region, define a box in the
[runtime TOML](config/production.example.toml) in north, west, south, east
order. The one top-level setting selects it for both ERA5 and CAMS.

```toml
region = "fr_large"

[regions]
fr_large = [52, -6, 41, 10]
```

Set this before seeding. Use a new name for changed bounds and a separate
state directory for independent queues. Keep boxes regional and within
provider and local storage limits. Antimeridian crossings are unsupported.
The [runbook](docs/operations.md#operation) covers seeding and recovery.

## Dataset guides

| Dataset | Current selection | Guide |
| --- | --- | --- |
| ERA5 | Hourly, 0.25°, 51 × 55 centres in `gb_large` | [Coverage, SST masks and GRIB correction](docs/datasets/era5/README.md) |
| CAMS solar radiation | 15 minutes, 0.1°, 125 × 135 centres in `gb_large` | [Missing intervals, masks and recent data](docs/datasets/cams/README.md) |
| Satellite imagery | EUMETView historical and ongoing SEVIRI and FCI maps, 5–15 minutes, original JPEGs | [Coverage, storage and reuse](docs/datasets/satellite/README.md) |
| Prices and calendars | Day-ahead prices, market indices, imbalance, Agile, gas, school holidays and COVID policies | [Availability, interpretation and licences](docs/prices-and-calendars.md) |
| GB electricity | Live Sheffield and Elexon vintages, NESO demand, GSP flows, regional PV and capacity | [Coverage, revisions and settlement times](docs/datasets/electricity/README.md) |
| Distributed energy resources | Separate DNO registers, REPD, Ofgem, Sheffield, NESO, DESNZ and OpenStreetMap snapshots | [Coverage and login gaps](docs/datasets/der/README.md) · [Start the timer](docs/operations.md#der-registers) · [Matching proposal](docs/der-registers.md) |
| OCF UK PV | Five- and thirty-minute series from individual systems | [Snapshot, units and quality flags](docs/datasets/uk-pv/README.md) |

ERA5 includes irradiance. We prefer CAMS for future solar experiments where available.
Forecast archiving may move here later. The existing nwp-archivist continues
independently and ENS reuse remains on hold.

## Start here

`src/grid2100_data/` contains the acquisition code and readers, `tests/` the recovery and
validation tests, `catalogue/` the dataset register and `config/` the example
settings. See `scripts/` for diagnostics, `systemd/` for scheduling and `docs/`
for the dataset guides and runbooks. Archives and credentials live outside Git.

- [Operations, recovery and Icechunk access](docs/operations.md) — read this first.
- [Repository responsibilities](docs/repository-structure.md)
- [Inventory and Christmas acquisition plan, 20 December 2026](docs/data-acquisition-plan-2026-12-20.md)
- [Catalogue and storage design](docs/catalogue-design.md)
- [Historical demand explorer – data quality and licence notes](docs/demand-explorer.md)
- [Free GB energy prices, school holidays and COVID restrictions](docs/prices-and-calendars.md)
- [Machine-readable dataset catalogue](catalogue/datasets.json)
- [Proposed variables and domains](config/acquisition-plan.json)
- [Runtime configuration example](config/production.example.toml)
- [Diagnostic evidence](docs/diagnostics/)

The [installation and operating instructions](docs/operations.md#operation)
cover the workstation deployment. Use the live queue to check progress and
blocked tasks. An enabled timer can be waiting on an issue that needs review.

```bash
.venv/bin/python -B scripts/health.py
.venv/bin/grid2100 status
journalctl --user -u grid2100-era5.service -u grid2100-cams.service -n 20 --no-pager
```

For public electricity on a configured workstation, run one poll or one
bounded history batch with the commands below. See [electricity
timers](docs/operations.md#electricity-timers) for unattended operation.

```bash
.venv/bin/python -B -m grid2100_data.power live
.venv/bin/python -B -m grid2100_data.power frequency
.venv/bin/python -B -m grid2100_data.power history
```

Use the [price and calendar timers](docs/operations.md#price-and-calendar-timers)
for the other public series. For a local summary run
`.venv/bin/python -B scripts/health.py --json`. It reads the queue and worker
heartbeats without contacting any providers.

Acquisition does not depend on Codex, SSH, the laptop or ChatGPT.
See the [downloader review](docs/downloader-review-2026-12-20.md) for recovery
tests and the acquisition plan for assessments of Google ARCO and Dynamical.org.
For Meteosat, [install the satellite timer](docs/operations.md#eumetview-timer)
to collect new images while filling the historical archive.

## Development and diagnostics

The `grid2100-data` package exposes the `grid2100` command and the
`grid2100_data` Python module. Run `uv run grid2100 --help` after setup.
Python dependencies are isolated in `.venv/`, managed by `uv`, with `uv.lock`.
Do not update the live environment while its workers run.
No dependencies are imported from the other research repositories. Diagnostics use
Polars, PyArrow, Zarr/Icechunk and ecCodes; no pandas, DuckDB or MLflow workflows.

```bash
uv sync --locked
uv run python scripts/validate_catalogue.py
uv run python -m pytest -q
uv run ruff check src tests
uv run scripts/inspect_ens_delta.py /path/to/weather-delta-table --output /path/to/inventory.json
```

The read-only inventory scripts accept source paths as arguments. Network probes
are explicit commands; importing them does not contact providers. `probe_providers.py`
checks metadata/authentication; `probe_cds_sample.py` is separately opt-in and can
retrieve only two fixed one-hour samples. They are diagnostics, **not production workers**.

In this Codex sandbox, the Snap launcher and asynchronous Zarr/Icechunk I/O were
restricted. The installed `/snap/astral-uv/current/bin/uv` binary worked directly;
bounded read-only Zarr inspection worked outside the sandbox. Host disk mounts
are writable; sandbox read-only mounts must not be mistaken for a disk failure.

The recovery suite uses local HTTP fixtures and temporary stores; it submits no
provider requests. Two GRIB integration cases use ignored diagnostic samples and
skip on fresh clones without them. See the runbook for full workstation evidence.

The initial code and documentation were published with Jack’s approval. The data archives stay local.
