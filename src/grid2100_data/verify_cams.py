"""Offline audit of a full CAMS backfill against its monthly provider ZIPs."""

import json
from contextlib import ExitStack, closing

import numpy as np

from . import cams, precision
from .cams import require
from .http import digest_file
from .reader import CamsReader
from .regions import region
from .state import task_id
from .storage import ArchiveGuard, load_config


def check_month(guard, crop, reader, commits, year, month):
    """Check a single direct download against the pinned final snapshot."""
    req = cams.selection(year, month, crop)
    key = task_id("ads", dict(req, region=crop.descriptor()))
    manifest = f"manifests/cams/{crop.name}/{key}.json"
    record = json.loads(guard.path(manifest).read_text())
    path = guard.path(cams.raw_path(req, crop))
    receipt = json.loads(path.with_name(path.name + ".receipt.json").read_text())
    require(
        record["task_id"] == key
        and record["dataset"] == cams.DATASET
        and record["version"] == cams.VERSION
        and record["request"] == req
        and record["region"] == crop.descriptor()
        and record["source_path"] == cams.raw_path(req, crop)
        and record["icechunk_path"] == cams.store(crop)
        and record["layout_version"] == reader.layout == precision.VERSION
        and (record["icechunk_snapshot"], manifest) == commits[key],
        "CAMS manifest does not match the requested month and commit",
    )
    require(
        receipt == record["receipt"]
        and receipt["complete"] is True
        and receipt["source_id"] == "ads:" + key
        and receipt["request_id"] == record["request_id"]
        and receipt["received_at"]
        and receipt["bytes"] == path.stat().st_size
        and receipt["sha256"] == digest_file(path),
        "CAMS receipt or ZIP checksum differs",
    )
    group = reader.group
    times = cams.interval_ends(year, month)
    lo = (cams.month_start(year, month) - cams.month_start(cams.FIRST, 1)) // cams.STEP
    hi = lo + len(times)
    marker = group["_ingest"][key].attrs
    require(
        marker["task_id"] == key
        and marker["manifest"] == manifest
        and marker["time_indices"] == [lo, hi]
        and marker["source_sha256"] == receipt["sha256"]
        and marker["validation"] == record["validation"]
        and marker["validation"]["interval_count"] == len(times)
        and np.all(group["_coverage/present"][lo:hi] == 1)
        and np.array_equal(group["time"][lo:hi], times),
        "CAMS ingest marker or coverage differs",
    )
    with ExitStack() as stack:
        fields, metadata = cams.open_month(stack, path, year, month, times, crop.axes("cams"))
        for name, (var, iy, ix) in fields.items():
            guard.check()
            stats = record["validation"]["fields"][name]
            require(all(stats[k] == v for k, v in metadata[name].items()), "CAMS metadata differs")
            # Compare provider codes directly, independently of the writer's float conversion.
            var.set_auto_maskandscale(False)
            expected = var[:][:, iy, ix]
            expected[expected > precision.CAMS_RANGE[1]] = precision.CAMS_FILL
            valid = int(np.count_nonzero(expected != precision.CAMS_FILL))
            require(valid > 0 and valid == stats["valid_values"], f"Invalid CAMS count for {name}")
            require(np.array_equal(group[name][lo:hi], expected), f"CAMS data mismatch for {name}")
    return record


def verify(guard, crop):
    """Read every coordinate, interval and value without contacting ADS."""
    reader = CamsReader(guard.path(cams.store(crop)))
    group = reader.group
    require("grid2100_layout_version" in group.attrs, "Missing CAMS layout")
    cams.layout(group, crop)
    require(np.all(group["_coverage/present"][:] == 1), "Incomplete CAMS backfill")
    commits = {
        s.metadata["task_id"]: (s.id, s.metadata["manifest"])
        for s in reader.repository.ancestry(snapshot_id=reader.snapshot_id)
        if "task_id" in s.metadata
    }
    months = 0
    for year in range(cams.FIRST, cams.STOP):
        for month in range(1, 13):
            check_month(guard, crop, reader, commits, year, month)
            months += 1
        print(f"Verified CAMS through {year}", flush=True)
    guard.check()
    require(
        reader.repository.lookup_branch("main") == reader.snapshot_id, "CAMS changed during audit"
    )
    return dict(
        snapshot=reader.snapshot_id,
        months=months,
        intervals=group["time"].shape[0],
        fields=len(cams.FIELDS),
        region=crop.descriptor(),
        version=cams.VERSION,
    )


if __name__ == "__main__":
    config = load_config()
    with closing(ArchiveGuard(config)) as guard:
        print(json.dumps(verify(guard, region(config))))
