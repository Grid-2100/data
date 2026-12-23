"""Bootstrap confinement before importing any multithreaded native libraries."""

import argparse
import json
import os
import sqlite3
from pathlib import Path

from . import RESOURCES
from .storage import ArchiveGuard, BudgetExceeded, StorageUnavailable, load_config, restrict_writes


def _run():
    parser = argparse.ArgumentParser(description="Grid 2100 unattended acquisition")
    parser.add_argument("--config", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("lane", choices=["era5", "pv", "cams"])
    run.add_argument("--max-tasks", type=int)
    sub.add_parser("seed")
    sub.add_parser("seed-cams")
    sub.add_parser("status")
    retry = sub.add_parser("retry")
    retry.add_argument("task_id")
    retry.add_argument("--new-request", action="store_true")
    args = parser.parse_args()
    config = load_config(args.config)
    state_root = Path(config["state_root"])
    if args.command == "status":
        db = sqlite3.connect(f"file:{state_root / 'acquisition.sqlite'}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        counts = [
            dict(x)
            for x in db.execute(
                "SELECT lane,kind,status,json_extract(payload,'$.region.name') AS region,COUNT(*) AS count FROM tasks GROUP BY lane,kind,status,region"
            )
        ]
        blocked = [
            dict(x)
            for x in db.execute(
                "SELECT id,lane,kind,status,error,attempts FROM tasks WHERE status IN ('blocked','quarantined')"
            )
        ]
        health = {p.stem: json.loads(p.read_text()) for p in state_root.glob("health-*.json")}
        print(json.dumps(dict(counts=counts, blocked=blocked, health=health), indent=2))
        return
    os.umask(0o027)
    state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    guard = ArchiveGuard(config, create=False)
    restrict_writes([guard.fd, state_root])
    for key, value in {
        "POLARS_MAX_THREADS": "4",
        "RAYON_NUM_THREADS": "4",
        # Leave room for blocking I/O and Zarr threads under systemd TasksMax.
        "TOKIO_WORKER_THREADS": "4",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TMPDIR": str(state_root / "tmp"),
    }.items():
        os.environ[key] = value
    (state_root / "tmp").mkdir(exist_ok=True)
    from .state import State

    if args.command == "seed" or (args.command == "run" and args.lane == "era5"):
        # Existing ARCO keys predate explicit clipping bounds. Never reinterpret them.
        expected = {
            "start": "2001-01-01T00:00:00Z",
            "arco_end_exclusive": "2026-01-01T00:00:00Z",
            "cds_end_exclusive": "2026-12-15T00:00:00Z",
            "allocated_end_exclusive": "2027-01-01T00:00:00Z",
        }
        if any(config["era5"][k] != v for k, v in expected.items()):
            raise SystemExit(
                "This ERA5 edition requires the original selection and allocated time axis"
            )
    if args.command == "seed-cams" or (args.command == "run" and args.lane == "cams"):
        plan = json.loads((RESOURCES / "config/acquisition-plan.json").read_text())
        if (
            not plan["cams_bulk_enabled"]
            or "cams-gridded-solar-gb" not in plan["authorised_bulk_datasets"]
        ):
            raise SystemExit("CAMS backfill is disabled in the acquisition plan")
    if args.command == "seed-cams":
        from .cams import seed_cams

        print(json.dumps(seed_cams(State(state_root), config), indent=2))
        return
    if args.command == "seed":
        from .seed import seed

        print(json.dumps(seed(State(state_root), config), indent=2))
        return
    if args.command == "retry":
        state = State(state_root)
        try:
            state.retry(args.task_id, args.new_request)
        except ValueError as exc:
            parser.error(str(exc))
        print(
            "Task made eligible for retry; the worker will preserve its existing provider job unless explicitly reset."
        )
        return
    if not config["acquisition"]["bulk_downloads_enabled"]:
        raise SystemExit("Bulk acquisition is disabled in this configuration")
    from .worker import run

    try:
        run(config, guard, args.lane, args.max_tasks)
    except BlockingIOError:
        print("A worker already holds this lane's lock.")


def main():
    try:
        _run()
    except (StorageUnavailable, BudgetExceeded) as exc:
        print(json.dumps(dict(status="storage_paused", reason=str(exc))), flush=True)
        raise SystemExit(75)


if __name__ == "__main__":
    main()
