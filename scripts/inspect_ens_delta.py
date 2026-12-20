"""Read-only inspection of a simple, local Delta weather table (no data writes).

Reads the latest single-file checkpoint and subsequent transaction logs. Pins the
latest version present at start. Samples coordinates and NaN counts from selected
partitions; no full archive scan. Deliberately rejects unsupported Delta features.
Outputs inventory metadata, never copies weather values into the source tree.
"""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from urllib.parse import unquote

import h3
import polars as pl
import pyarrow.parquet as pq


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sample-date", action="append", default=[])
    args = parser.parse_args()
    root = args.root.resolve()
    if root == args.output.resolve() or root in args.output.resolve().parents:
        raise ValueError("Output must be outside the inspected archive")
    log = root / "_delta_log"
    checkpoint = json.loads((log / "_last_checkpoint").read_text())
    if checkpoint.get("parts") or checkpoint.get("v2Checkpoint"):
        raise ValueError("This diagnostic supports single-file checkpoints only")
    version = max(int(p.stem) for p in log.glob("*.json") if p.stem.isdigit())
    active, metadata, protocol = {}, None, None

    def apply(action):
        nonlocal metadata, protocol
        if action.get("remove"):
            active.pop(action["remove"]["path"], None)
        if action.get("add"):
            a = action["add"]
            if a.get("deletionVector"):
                raise ValueError("Deletion vectors require a full Delta reader")
            a["partitionValues"] = dict(a["partitionValues"])
            active[a["path"]] = a
        if action.get("metaData"):
            metadata = action["metaData"]
        if action.get("protocol"):
            protocol = action["protocol"]

    for action in pq.read_table(log / f'{checkpoint["version"]:020}.checkpoint.parquet').to_pylist():
        apply(action)
    for v in range(checkpoint["version"] + 1, version + 1):
        for line in (log / f"{v:020}.json").read_text().splitlines():
            apply(json.loads(line))
    if protocol is None or protocol["minReaderVersion"] != 1:
        raise ValueError("Unsupported Delta reader protocol")
    by_time = defaultdict(list)
    rows, null_rows, null_runs, counts = 0, Counter(), defaultdict(list), Counter()
    absent_stats = defaultdict(list)
    fields = [f["name"] for f in json.loads(metadata["schemaString"])["fields"]
              if f["name"] not in metadata["partitionColumns"]]
    for a in active.values():
        t = datetime.fromisoformat(a["partitionValues"]["init_time"].replace("Z", "+00:00"))
        t = t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
        by_time[t].append(a)
        stats = json.loads(a["stats"])
        n = stats["numRecords"]
        rows += n
        counts[n] += 1
        for name in fields:
            if name not in stats.get("nullCount", {}):
                absent_stats[name].append(t.isoformat())
        for name, count in stats.get("nullCount", {}).items():
            null_rows[name] += count
            if count == n:
                null_runs[name].append(t.isoformat())
    dates = sorted(by_time)
    daily = {t.date() for t in dates}
    expected = [dates[0].date() + timedelta(days=d) for d in range((dates[-1].date()-dates[0].date()).days+1)]
    report = {
        "inspected_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_path": str(root), "delta_version": version,
        "checkpoint_version": checkpoint["version"], "table_id": metadata["id"],
        "schema": json.loads(metadata["schemaString"]),
        "active_files": len(active), "active_bytes": sum(a["size"] for a in active.values()),
        "total_rows_from_statistics": rows, "rows_per_file": dict(counts),
        "init_count": len(dates), "first_init": dates[0].isoformat(), "last_init": dates[-1].isoformat(),
        "init_hours_utc": sorted({t.hour for t in dates}),
        "missing_daily_initialisations": [str(d) for d in expected if d not in daily],
        "null_rows_from_statistics": dict(null_rows),
        "all_null_initialisations_by_variable": dict(null_runs),
        "initialisations_without_null_statistics_by_variable": dict(absent_stats),
        "limitations": "Null statistics do not establish absence of floating NaN or prove member/lead completeness outside samples.",
        "samples": [],
    }
    for date in args.sample_date:
        t = datetime.fromisoformat(date).replace(tzinfo=timezone.utc)
        files = [(root / unquote(a["path"])).resolve() for a in by_time[t]]
        if not files or any(root not in p.parents for p in files):
            raise ValueError("Invalid or absent sample partition")
        lf = pl.scan_parquet(files, hive_partitioning=False)
        coords = lf.select("h3_index", "ensemble_member", "valid_time").unique().collect(engine="streaming")
        cells = sorted(coords["h3_index"].unique().to_list())
        centres = [h3.cell_to_latlng(h3.int_to_str(c)) for c in cells]
        member_counts = coords.group_by("ensemble_member").len()["len"]
        steps = sorted({(v-t).total_seconds()/3600 for v in coords["valid_time"].unique().to_list()})
        finite = lf.select([
            pl.col(c).is_nan().sum().alias(c) for c in lf.collect_schema().names()
            if lf.collect_schema()[c] in (pl.Float32, pl.Float64)
        ]).collect(engine="streaming").to_dicts()[0]
        report["samples"].append({
            "init_time": t.isoformat(), "unique_coordinate_rows": coords.height,
            "cells": len(cells), "h3_resolutions": sorted({h3.get_resolution(h3.int_to_str(c)) for c in cells}),
            "h3_centre_bounds_nwse": [max(x[0] for x in centres), min(x[1] for x in centres), min(x[0] for x in centres), max(x[1] for x in centres)],
            "members": sorted(coords["ensemble_member"].unique().to_list()), "lead_hours": steps,
            "coordinate_rows_per_member_min_max": [member_counts.min(), member_counts.max()],
            "floating_nan_counts": finite,
            "physical_columns": lf.collect_schema().names(),
            "columns_absent_from_sample_file": sorted(set(fields)-set(lf.collect_schema().names())),
        })
        print(f"Inspected {date}: {len(cells)} cells, {len(steps)} leads", flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k:v for k,v in report.items() if k not in ["schema", "all_null_initialisations_by_variable", "initialisations_without_null_statistics_by_variable", "samples"]}, indent=2))


if __name__ == "__main__":
    main()
