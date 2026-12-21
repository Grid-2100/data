"""Audit the first ERA5 pressure month and optionally commit its three missing pixels.

Run with the ERA5 worker stopped. Requires the original local GRIB and snapshot.
No network or queue changes. Use --apply to write a new immutable snapshot.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ORIGINAL = "aa00b48d3d543dc1612f86622b6e87b6bcabaea4445188a9e8c309eb12282bfd"
SOURCE_SHA = "6b2e2ae3814ff3f871fd21ced01ccf0b285b03cb238e10444a6d0c0b32fde7e5"
PARENT = "WEXJGCDJHQYXQ4C8TVC0"
STORE = "standardised/era5/gb-surroundings/pressure-levels.icechunk"
TASK = {"kind": "correction", "id": "era5-pressure-201601-grib-bitmap-v1"}
MANIFEST = f"manifests/era5/{TASK['id']}.json"
START = "2016-01-01T00:00:00Z"
END = "2016-02-01T00:00:00Z"
EXPECTED = {
    ("2016-01-01T16:00:00Z", 54.50, 2.75),
    ("2016-01-17T15:00:00Z", 51.25, -4.00),
    ("2016-01-28T03:00:00Z", 51.75, -7.50),
}


def audit(group, data, guard, *, corrected):
    """Compare every decoded value in the month, allowing only the known differences."""
    from datetime import datetime, timezone

    import numpy as np

    from grid2100.weather import LEVELS, PL_ALIASES, check_window, epoch

    t0, t1 = check_window(group, epoch(START), data.shape[2])
    times = group["time"][t0:t1]
    lat, lon = group["latitude"][:], group["longitude"][:]
    patches = []
    for vi, name in enumerate(PL_ALIASES):
        for li, level in enumerate(LEVELS):
            guard.check()
            if not np.all(group["_coverage/present"][vi, li, t0:t1] == 1):
                raise ValueError("Incomplete pressure month")
            actual = group[name][t0:t1, li]
            wanted = data[vi, li]
            diff = (actual != wanted) & ~(np.isnan(actual) & np.isnan(wanted))
            count = np.count_nonzero(diff)
            if not count:
                continue
            if corrected or name != "z" or level != 900 or count != len(EXPECTED):
                raise ValueError(f"Unexpected differences in {name} at {level} hPa")
            for ti, y, x in np.argwhere(diff):
                stamp = datetime.fromtimestamp(int(times[ti]), timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                if (
                    (stamp, float(lat[y]), float(lon[x])) not in EXPECTED
                    or not np.isnan(actual[ti, y, x])
                    or wanted[ti, y, x] != 9999
                ):
                    raise ValueError("Unexpected geopotential difference")
                patches.append(
                    dict(
                        valid_time=stamp,
                        latitude=float(lat[y]),
                        longitude=float(lon[x]),
                        index=[int(t0 + ti), li, int(y), int(x)],
                        value=float(wanted[ti, y, x]),
                    )
                )
    if not corrected and len(patches) != len(EXPECTED):
        raise ValueError("Original snapshot does not contain exactly the expected gaps")
    return patches


def repair(guard, config, apply):
    import icechunk
    import zarr

    from grid2100.http import digest_file
    from grid2100.storage import atomic_json
    from grid2100.weather import (
        PL_ALIASES,
        already_committed,
        decode_grib,
        ensure_weather,
        finish_commit,
    )

    repo = icechunk.Repository.open(icechunk.local_filesystem_storage(str(guard.path(STORE))))
    path = guard.path(MANIFEST)
    existing = already_committed(repo, TASK)
    if existing and path.exists():
        manifest = json.loads(path.read_text())
        if manifest["icechunk_snapshot"] != existing[0] or manifest["supersedes"] != PARENT:
            raise ValueError("Inconsistent correction manifest")
        return manifest
    if not existing and (repo.lookup_branch("main") != PARENT or path.exists()):
        raise ValueError("Unexpected pressure snapshot or existing correction manifest")

    config = dict(config, region="historic", regions={"historic": [63, -16, 47, 6]})
    raw = guard.path(f"raw/ecmwf/era5/pressure/2016/01/{ORIGINAL}.grib")
    if digest_file(raw) != SOURCE_SHA:
        raise ValueError("Original pressure GRIB checksum mismatch")
    parent = zarr.open_group(repo.readonly_session(snapshot_id=PARENT).store, mode="r")
    ensure_weather(parent, "pressure", config)
    if ORIGINAL not in parent["_ingest"]:
        raise ValueError("Missing original pressure ingestion marker")
    payload = dict(product="pressure", variables=PL_ALIASES, start=START, end_exclusive=END)
    stage = guard.path(f"staging/{TASK['id']}/decoded.float32")
    try:
        data, _ = decode_grib(raw, dict(TASK, payload=payload), guard, config)
        changes = audit(parent, data, guard, corrected=False)
        report = dict(
            task_id=TASK["id"],
            supersedes=PARENT,
            source_task_id=ORIGINAL,
            source_sha256=SOURCE_SHA,
            source_path=str(raw.relative_to(guard.root)),
            icechunk_path=STORE,
            reason="Restore valid 9999 geopotential values masked by numeric sentinel comparison",
            variable="z",
            pressure_level_hpa=900,
            changes=changes,
            values_compared=int(data.size),
        )
        if not apply:
            return dict(report, dry_run=True)
        if not existing:
            session = repo.writable_session("main")
            if session.snapshot_id != PARENT:
                raise ValueError("Pressure snapshot changed during audit")
            group = zarr.open_group(session.store, mode="r+", use_consolidated=False)
            for change in changes:
                group["z"][tuple(change["index"])] = change["value"]
            audit(group, data, guard, corrected=True)
            snapshot = finish_commit(
                repo,
                session,
                group,
                TASK,
                guard,
                MANIFEST,
                dict(supersedes=PARENT, changes=changes),
            )
        else:
            # Killed after commit and before writing the external manifest.
            snapshot = existing[0]
        reader = zarr.open_group(repo.readonly_session(snapshot_id=snapshot).store, mode="r")
        audit(reader, data, guard, corrected=True)
        report.update(icechunk_snapshot=snapshot, validation="Full January 2016 GRIB equality")
        guard.check()
        atomic_json(path, report)
        return report
    finally:
        guard.check()
        stage.unlink(missing_ok=True)


def main():
    from grid2100.state import State
    from grid2100.storage import (
        ArchiveGuard,
        file_lock,
        load_config,
        reserve_space,
        restrict_writes,
    )

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    os.umask(0o027)
    config = load_config()
    guard = ArchiveGuard(config)
    state_root = Path(config["state_root"])
    restrict_writes([guard.fd, state_root])
    os.environ.update(OPENBLAS_NUM_THREADS="1", RAYON_NUM_THREADS="4", RUST_LOG="error")
    with file_lock(state_root / "locks/era5.lock", blocking=False):
        state = State(state_root)
        reserve_space(state, guard, "era5", 2 * 1024**3)
        try:
            print(json.dumps(repair(guard, config, args.apply), indent=2))
        finally:
            state.db.execute("DELETE FROM reservations WHERE lane='era5'")
            state.db.commit()
            guard.close()


if __name__ == "__main__":
    main()
