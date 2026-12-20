# Grid 2100

Our aim is to help electricity system operators reduce the cost and carbon emissions
of operating the grid. We develop and test forecasting ideas in public so that anyone
can understand them, challenge them, improve them and put them to work.

Grid 2100 is Jack Kelly's independent personal research project, separate from Open
Climate Fix and NGED. The first research focus is GB national electricity demand.
The current scope is **data infrastructure and acquisition planning only**.

## Start here

- [Inventory and Christmas acquisition plan, 20 December 2026](docs/data-acquisition-plan-2026-12-20.md)
- [Catalogue and storage design](docs/catalogue-design.md)
- [Machine-readable dataset catalogue](catalogue/datasets.json)
- [Proposed variables and domains](config/acquisition-plan.json)
- [Proposed storage configuration](config/storage.example.toml)
- [Diagnostic evidence](docs/diagnostics/)

**Bulk downloads have not been authorised or started.** There are no Grid 2100
timers or acquisition services yet. The two ERA5 diagnostic samples total less
than 1 MB and live in ignored `scratch/`. No existing project or archive was changed.

ERA5 irradiance **is included**, following Jack's correction on 20 December 2026.
CAMS remains the preferred irradiance source for future ML experiments. Google
ARCO ERA5 and Dynamical.org are explicitly assessed in the acquisition plan.

## Environment and diagnostics

Python dependencies are isolated in `.venv/`, managed by `uv`, with `uv.lock`.
No dependencies are imported from the other research repositories. Diagnostics use
Polars, PyArrow, Zarr/Icechunk and ecCodes; no pandas, DuckDB or MLflow workflows.

```bash
uv sync --locked
uv run scripts/validate_catalogue.py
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

No website, training pipeline, cloud resources or publication has been created.
