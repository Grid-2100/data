"""Read-only operator summary of configured Grid 2100 collections. No remote calls."""

import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from grid2100_data.storage import load_config

# Missing heartbeats are a reason to inspect a worker. Copernicus jobs can wait for a lock.
MAX_MINUTES = {
    "era5": 150,
    "cams": 150,
    "eumetview": 20,
    "der": 75,
    "pv": 90,
    "power-live": 15,
    "power-history": 60,
    "power-frequency": 26 * 60,
    "series-live": 30,
    "series-history": 45,
    "series-reference": 18 * 60,
}


def report(root, now):
    counts = defaultdict(lambda: defaultdict(int))
    with sqlite3.connect(f"file:{root}/acquisition.sqlite?mode=ro", uri=True) as db:
        rows = db.execute("""SELECT lane,status,attempts>0,COUNT(*) FROM tasks
             WHERE status!='superseded' AND NOT (lane='era5' AND json_extract(payload,'$.region.name') IS NULL)
             GROUP BY lane,status,attempts>0""")
        for lane, status, retry, n in rows:
            counts[lane][status] += n
            if status == "pending" and retry:
                counts[lane]["retrying"] += n
        der_files = db.execute("""
            SELECT count(*), coalesce(sum(json_extract(result,'$.bytes')),0)
            FROM tasks WHERE kind='der-file' AND status='done'
        """).fetchone()
        imagery = [
            dict(layer=layer, images=images or 0, gaps=gaps or 0, latest=latest)
            for layer, images, gaps, latest in db.execute("""
              SELECT json_extract(payload,'$.layer'), SUM(json_extract(result,'$.images')),
                     SUM(json_extract(result,'$.gaps')), MAX(json_extract(result,'$.latest'))
              FROM tasks WHERE lane='eumetview' GROUP BY 1 ORDER BY 1
            """)
        ]
    files = {
        p.stem.removeprefix("health-"): json.loads(p.read_text())
        for p in root.glob("health-*.json")
    }
    for lane in sorted(set(counts) | set(files)):
        log = files.get(lane, {})
        c = counts[lane]
        phase = log.get("phase", "unknown")
        age = (
            int((now - datetime.fromisoformat(log["updated_at"])).total_seconds() / 60)
            if log.get("updated_at")
            else None
        )
        blocked = c["blocked"] + c["quarantined"]
        pending = c["pending"] + c["running"]
        complete = c["done"] and not pending and not blocked
        flags = []
        if blocked:
            flags.append(f"{blocked} blocked")
        if log.get("errors"):
            flags.append("check " + ", ".join(log["errors"]))
        if phase in {"storage_paused", "degraded", "failed", "blocked", "error"}:
            flags.append(phase)
        if not complete and (age is None or age > MAX_MINUTES.get(lane, 60)):
            flags.append("check heartbeat")
        row = dict(
            lane=lane,
            phase=phase,
            minutes=age,
            done=c["done"],
            pending=pending,
            retrying=c["retrying"],
            blocked=blocked,
            attention=flags,
        )
        if lane == "eumetview":
            row["layers"] = imagery
        if lane == "der":
            row.update(files=der_files[0], bytes=der_files[1], waiting_access=c["waiting_access"])
        yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    rows = list(report(Path(load_config(args.config)["state_root"]), datetime.now(UTC)))
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print(
            f"{'Collection':19} {'Last phase':18} {'Age (min)':>9} {'Done':>7} {'Left':>7} {'Retry':>6} {'Blocked':>7}   Attention"
        )
        for r in rows:
            notes = list(r["attention"])
            if r.get("waiting_access"):
                notes.append(f"{r['waiting_access']} waiting for access")
            print(
                f"{r['lane']:19} {r['phase']:18} {str(r['minutes']):>9} {r['done']:7} {r['pending']:7} {r['retrying']:6} {r['blocked']:7}   {', '.join(notes)}"
            )
    if not rows or any(r["attention"] for r in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
