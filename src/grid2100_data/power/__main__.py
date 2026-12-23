"""Confine the worker before importing HTTP and native tabular libraries."""

import argparse
import os
from contextlib import closing
from pathlib import Path

from ..state import State
from ..storage import ArchiveGuard, file_lock, load_config, reserve_space, restrict_writes


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["live", "history", "frequency"])
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    config = load_config(args.config)
    settings = config["acquisition"]
    if (
        not settings["bulk_downloads_enabled"]
        or settings["paid_access_allowed"]
        or settings["requester_pays_allowed"]
    ):
        raise SystemExit("Requires free-only acquisition configuration")
    root = Path(config["state_root"])
    lane = "power-" + args.mode
    os.umask(0o027)
    with closing(ArchiveGuard(config)) as guard:
        restrict_writes([guard.fd, root])
        os.environ.update(
            POLARS_MAX_THREADS="4",
            OPENBLAS_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
            TMPDIR=str(root / "tmp"),
        )
        with file_lock(root / f"locks/{lane}.lock", blocking=False):
            state = State(root)
            state.recover(lane)
            if args.mode == "live":
                from .live import run

                size = 512 << 20
            elif args.mode == "frequency":
                from datetime import UTC, datetime

                from .frequency import seed
                from .history import run_frequency as run

                seed(state, datetime.now(UTC).date().isoformat())
                if not state.next(lane):
                    return
                size = 4 << 30
            else:
                from .history import run

                # Bound temporary sorting to this small queue inside write confinement.
                state.db.execute("PRAGMA temp_store=MEMORY")

                counts = state.counts(lane)
                if (
                    counts
                    and all(row["status"] == "done" for row in counts)
                    and (root / "health-power-history.json").is_file()
                ):
                    return

                size = 16 << 30
            reserve_space(state, guard, lane, size)
            try:
                run(guard, state)
            finally:
                with state.db:
                    state.db.execute("DELETE FROM reservations WHERE lane=?", (lane,))


if __name__ == "__main__":
    main()
