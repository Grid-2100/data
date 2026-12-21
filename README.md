# Grid 2100 data

Our aim is to help electricity system operators reduce the cost and carbon emissions
of operating the grid. We develop and test forecasting ideas in public so that anyone
can understand them, challenge them, improve them and put them to work.

Grid 2100 is Jack Kelly's independent personal research project, separate from Open
Climate Fix and NGED. The first research focus is GB national electricity demand.
The current scope is **data acquisition, validation and preparation**.

## Design aims

- **Use a common GB region.** Our target `gb_large` matches the offshore-inclusive
  box in nwp-archivist. Keep native cell centres within **49–61.5° N, 10° W–3.5° E**,
  including the edges. Record the actual footprint, grid and masks. Some regional
  products cover only part of this area. Current backfill bounds are listed below.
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
  Today's workers resume fixed backfills. Discovery and revision tracking are
  future work.
- **Make the tools easy to run independently.** Aim for small, testable Python
  commands, per-provider setup, configurable paths and optional scheduling.
  The current systemd installation is specific to Jack's workstation.
- **Plan for reuse.** We intend to use MIT for the code. Dataset licences and
  attribution remain separate. Future publication to Source Cooperative would
  use validated, versioned releases after a redistribution review. No automatic
  publication is configured.

## Dataset guides

| Dataset | Current selection | Guide |
| --- | --- | --- |
| ERA5 | Hourly, 0.25°, 47–63° N, 16° W–6° E | [Coverage, SST masks and GRIB correction](docs/datasets/era5/README.md) |
| CAMS solar radiation | 15 minutes, 0.1°, 49.5–61.5° N, 9° W–2.5° E | [Missing intervals, masks and recent data](docs/datasets/cams/README.md) |
| OCF UK PV | Five- and thirty-minute series from individual systems | [Snapshot, units and quality flags](docs/datasets/uk-pv/README.md) |

Both current weather selections predate the common crop. ERA5 includes
irradiance. We prefer CAMS for future solar experiments where available.
Forecast archiving may move here later. The existing nwp-archivist continues
independently and ENS reuse remains on hold.

## Start here

`grid2100/` contains the acquisition code and readers, `tests/` the recovery and
validation tests, `catalogue/` the dataset register and `config/` the example
settings. See `scripts/` for diagnostics, `systemd/` for scheduling and `docs/`
for the dataset guides and runbooks. Archives and credentials live outside Git.

- [Operations, recovery and Icechunk access](docs/operations.md) — read this first.
- [Repository responsibilities](docs/repository-structure.md)
- [Inventory and Christmas acquisition plan, 20 December 2026](docs/data-acquisition-plan-2026-12-20.md)
- [Catalogue and storage design](docs/catalogue-design.md)
- [Machine-readable dataset catalogue](catalogue/datasets.json)
- [Proposed variables and domains](config/acquisition-plan.json)
- [Runtime configuration example](config/production.example.toml)
- [Diagnostic evidence](docs/diagnostics/)

The [installation and operating instructions](docs/operations.md#operation)
cover the workstation deployment. Use the live queue to check progress and
blocked tasks. An enabled timer can be waiting on an issue that needs review.

```bash
.venv/bin/python -m grid2100 status
journalctl --user -u grid2100-era5.service -u grid2100-cams.service -n 20 --no-pager
```

Acquisition does not depend on Codex, SSH, the laptop or ChatGPT.
See the [downloader review](docs/downloader-review-2026-12-20.md) for recovery
tests and the acquisition plan for assessments of Google ARCO and Dynamical.org.

## Development and diagnostics

Python dependencies are isolated in `.venv/`, managed by `uv`, with `uv.lock`.
Do not update the live environment while its workers run.
No dependencies are imported from the other research repositories. Diagnostics use
Polars, PyArrow, Zarr/Icechunk and ecCodes; no pandas, DuckDB or MLflow workflows.

```bash
uv sync --locked
uv run python scripts/validate_catalogue.py
uv run python -m pytest -q
uv run ruff check grid2100 tests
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
