"""Enter write confinement before importing libraries with native thread pools."""

import argparse
import os
from contextlib import closing
from pathlib import Path

from ..state import State
from ..storage import ArchiveGuard, file_lock, load_config, reserve_space, restrict_writes


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("live", "history", "reference"))
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    config = load_config(args.config)
    flags = config["acquisition"]
    if not flags["bulk_downloads_enabled"] or any(
        flags[key]
        for key in ("paid_access_allowed", "requester_pays_allowed", "cloud_compute_allowed")
    ):
        raise SystemExit("Requires free-only acquisition configuration")
    root = Path(config["state_root"])
    os.umask(0o027)
    name = "series-" + args.mode
    with closing(ArchiveGuard(config)) as guard:
        restrict_writes([guard.fd, root])
        os.environ.update(
            POLARS_MAX_THREADS="3",
            OPENBLAS_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
            TMPDIR=str(root / "tmp"),
        )
        with file_lock(root / f"locks/{name}.lock", blocking=False):
            state = State(root)
            state.db.execute("PRAGMA temp_store=MEMORY")
            state.recover(name)
            if args.mode == "live":
                from .live import run
            elif args.mode == "reference":
                from .reference import run
            else:
                from .history import run

                if not state.next(name) and (root / "series-history-seeded.json").exists():
                    return
            reserve_space(state, guard, name, (1 if args.mode == "live" else 4) << 30)
            try:
                run(guard, state)
            finally:
                with state.db:
                    state.db.execute("DELETE FROM reservations WHERE lane=?", (name,))


if __name__ == "__main__":
    main()
