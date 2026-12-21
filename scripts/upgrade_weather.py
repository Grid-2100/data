"""Convert an existing Grid 2100 regional weather store without changing old snapshots."""

import argparse
import os
from pathlib import Path

from grid2100_data.storage import (
    ArchiveGuard,
    file_lock,
    load_config,
    reserve_space,
    restrict_writes,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=["cams", "pressure", "single"])
    parser.add_argument("--config", type=Path)
    parser.add_argument("--region", help="Existing region name, defaults to configured region")
    args = parser.parse_args()
    os.umask(0o027)
    config = load_config(args.config)
    state_root = Path(config["state_root"])
    guard = ArchiveGuard(config)
    restrict_writes([guard.fd, state_root])
    import icechunk
    import zarr

    from grid2100_data.cams import VERSION
    from grid2100_data.regions import Region, region
    from grid2100_data.state import State
    from grid2100_data.upgrade import migrate

    zarr.config.set({"async.concurrency": 12, "threading.max_workers": 8})
    active = region(config)
    name = Region(args.region, active.bounds).name if args.region else active.name
    lane = "cams" if args.kind == "cams" else "era5"
    if lane == "cams":
        relative = f"standardised/cams/{VERSION}/{name}.icechunk"
    else:
        relative = f"standardised/era5/{name}/{args.kind}-levels.icechunk"
    lock = lane if name == active.name else f"archive-{lane}-{name}"
    reservation = f"precision-{lane}-{name}"
    with file_lock(state_root / f"locks/{lock}.lock", blocking=False):
        state = State(state_root)
        path = guard.path(relative)
        repo = icechunk.Repository.open(icechunk.local_filesystem_storage(str(path)))
        session = repo.readonly_session("main")
        group = zarr.open_group(session.store, mode="r", use_consolidated=False)
        # Dense output plus overhead, even for a partially acquired region.
        size = sum(group[n].size for n in group.attrs["variables"])
        reserve_space(state, guard, reservation, size * (2 if lane == "cams" else 8) + (1 << 30))
        try:
            print(relative, "source", session.snapshot_id, flush=True)
            print(relative, "verified", migrate(repo, guard, args.kind), flush=True)
        finally:
            state.db.execute("DELETE FROM reservations WHERE lane=?", (reservation,))
            state.db.commit()


if __name__ == "__main__":
    main()
