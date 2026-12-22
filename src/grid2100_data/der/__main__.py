"""Run a bounded DER backfill or refresh inside the archive write guard."""

import os
from contextlib import closing
from pathlib import Path

from ..state import State
from ..storage import ArchiveGuard, file_lock, load_config, reserve_space, restrict_writes


def main():
    config = load_config()
    flags = config["acquisition"]
    if not flags["bulk_downloads_enabled"] or any(
        flags[k] for k in ("paid_access_allowed", "requester_pays_allowed", "cloud_compute_allowed")
    ):
        raise SystemExit("Requires free-only acquisition configuration")
    root = Path(config["state_root"])
    os.umask(0o077)
    with closing(ArchiveGuard(config)) as guard:
        restrict_writes([guard.fd, root])
        os.environ["POLARS_MAX_THREADS"] = "2"
        from .worker import LANE, run, seed

        with file_lock(root / "locks/der.lock", blocking=False):
            state = State(root)
            state.recover(LANE)
            seed(state)
            if not state.next(LANE):
                return
            reserve_space(state, guard, LANE, 8 << 30)
            try:
                run(guard, state)
            finally:
                with state.db:
                    state.db.execute("DELETE FROM reservations WHERE lane=?", (LANE,))


if __name__ == "__main__":
    main()
