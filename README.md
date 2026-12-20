# Grid 2100 data

Our aim is to help electricity system operators reduce the cost and carbon emissions
of operating the grid. We develop and test forecasting ideas in public so that anyone
can understand them, challenge them, improve them and put them to work.

Grid 2100 is Jack Kelly's independent personal research project, separate from Open
Climate Fix and NGED. The first research focus is GB national electricity demand.
The current scope is **data acquisition, validation and preparation**.

## Start here

- [Operations, recovery and Icechunk access](docs/operations.md) — read this first.
- [Repository responsibilities](docs/repository-structure.md)

- [Inventory and Christmas acquisition plan, 20 December 2026](docs/data-acquisition-plan-2026-12-20.md)
- [Catalogue and storage design](docs/catalogue-design.md)
- [Machine-readable dataset catalogue](catalogue/datasets.json)
- [Proposed variables and domains](config/acquisition-plan.json)
- [Runtime configuration example](config/production.example.toml)
- [Diagnostic evidence](docs/diagnostics/)

**ERA5 and CAMS are running unattended under user systemd.** Their regional
weather arrays use Icechunk, with original provider bytes and receipts retained.
The public OCF UK PV snapshot is complete: 263 files, 6,249,299,834 bytes at revision
`02f17566e1b1a56dc8fd25cfabec67f065066e07`. PV retains native Parquet and CSV.
The GB CAMS queue spans January 2005 through December 2025. The gridded archive
contains eight fields of 15-minute irradiation. Read [the two-round downloader
review](docs/downloader-review-2026-12-20.md) for known provider gaps and the
January 2016 ERA5 pressure correction. ENS reuse remains on hold.

```bash
.venv/bin/python -m grid2100 status
journalctl --user -u grid2100-era5.service -u grid2100-cams.service -n 20 --no-pager
```

Acquisition does not depend on Codex, SSH, the laptop or ChatGPT. The catalogue is
a versioned register; use the commands above for current progress.

ERA5 irradiance **is included**, following Jack's correction on 20 December 2026.
CAMS remains the preferred irradiance source for future ML experiments. Google
ARCO ERA5 and Dynamical.org are explicitly assessed in the acquisition plan.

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
