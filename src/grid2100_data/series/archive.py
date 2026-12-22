"""Versioned raw responses and Parquet. Commit the manifest after both are durable."""

import gzip
import hashlib
import json
from datetime import datetime

import polars as pl

from .. import RESOURCES
from ..http import digest_file
from ..power.common import atomic_file, fetch, parquet, require, with_receipt
from ..state import task_id, utcnow
from ..storage import atomic_json

LICENCES = {
    r["id"]: r["licence"]
    for r in json.loads((RESOURCES / "catalogue/datasets.json").read_text())["records"]
}


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def store(
    client,
    guard,
    state,
    *,
    key,
    dataset,
    provider,
    url,
    convert,
    params=None,
    extension="json",
    fixed=False,
    version=None,
    limit=3 << 20,
):
    """Each key has one writer. Reuse committed history and replay interrupted conversions."""
    # History uses a snapshot date and provider path. Live series use receipt days.
    live = "/live/" in key
    stream = task_id(dataset, dict(url=url, params=params or {}))
    base = guard.path("manifests/" + key)
    if live:
        pending = base / f"pending-{stream}.json"
        latest = state.root / f"series-receipts/{stream}.json"
    else:
        pending = base.with_name(base.name + ".pending.json")
        latest = base.with_name(base.name + ".json")
    previous = read(latest)
    if fixed and previous.get("validation") == "passed":
        require(
            previous["url"] == url
            and previous["parameters"] == (params or {})
            and previous.get("source_version") == version,
            "Changed source for immutable partition",
        )
        for path, digest in (("raw", "raw_sha256"), ("parquet", "parquet_sha256")):
            require(
                digest_file(guard.path(previous[path])) == previous[digest],
                "Checkpoint integrity failure",
            )
        return previous
    record = read(pending)
    if record and guard.path(record["raw"]).exists():
        require(
            record["url"] == url
            and record["parameters"] == (params or {})
            and record.get("source_version") == version,
            "Pending request identity changed",
        )
        raw = guard.path(record["raw"])
        data = raw.read_bytes()
        body = gzip.decompress(data) if raw.suffix == ".gz" else data
        require(hashlib.sha256(body).hexdigest() == record["sha256"], "Damaged pending capture")
    else:
        body, record = fetch(client, guard, state, provider, url, params, limit)
        if (
            live
            and previous.get("validation") == "passed"
            and previous.get("sha256") == record["sha256"]
            and previous["parameters"] == record["parameters"]
            and previous["url"] == url
        ):
            pending.unlink(missing_ok=True)
            return previous
        at = datetime.fromisoformat(record["received_at"])
        stem = f"{key}/{at:%Y/%m/%d/%H%M%S%f}" if live else key
        table = f"{key}/{at:%Y/%m/%d}" if live else key
        suffix = extension + ".gz" if live else extension
        record.update(
            dataset=dataset,
            source_version=version,
            licence=LICENCES[dataset],
            raw=f"raw/{stem}.{suffix}",
            parquet=f"standardised/{table}.parquet",
            manifest=f"manifests/{stem}.json",
            publication_time=None,
            issue_time=None,
        )
        atomic_json(pending, record)
        raw = guard.path(record["raw"])
        with atomic_file(raw) as part:
            part.write_bytes(body if not live else gzip.compress(body, compresslevel=4, mtime=0))
            check = part.read_bytes()
            require(
                (gzip.decompress(check) if live else check) == body,
                "Raw readback failure",
            )
    manifest = guard.path(record["manifest"])
    try:
        frame, coverage = convert(body)
    except Exception as exc:
        atomic_json(manifest, dict(record, validation="failed", error=type(exc).__name__))
        pending.unlink()
        raise
    target = guard.path(record["parquet"])
    fresh = with_receipt(frame, record)
    if live and target.exists():
        prior = pl.read_parquet(target)
        combined = pl.concat([prior, fresh]).unique(
            subset=frame.columns, keep="first", maintain_order=True
        )
        if combined.height > prior.height:
            parquet(target, combined)
    else:
        parquet(target, fresh)
    record.update(
        rows=frame.height,
        coverage=coverage,
        validation="passed",
        validated_at=utcnow(),
        raw_sha256=digest_file(raw),
        parquet_sha256=None if live else digest_file(target),
    )
    guard.check()
    atomic_json(manifest, record)
    if live:
        atomic_json(latest, record)
    pending.unlink()
    return record


def error_text(exc):
    if type(exc) is ValueError:
        return str(exc)[:120]
    response = getattr(exc, "response", None)
    return type(exc).__name__ + (f" {response.status_code}" if response is not None else "")


class Poll:
    def __init__(self, state, lane):
        self.path = state.root / f"health-series-{lane}.json"
        self.feeds = read(self.path).get("feeds", {})
        self.errors = {}

    def check(self, key, action):
        try:
            r = action()
            self.feeds[key] = dict(
                checked_at=utcnow(),
                received_at=r["received_at"],
                rows=r["rows"],
                manifest=r["manifest"],
            )
            return r
        except Exception as exc:
            self.errors[key] = error_text(exc)
            return None

    def finish(self):
        result = dict(
            phase="degraded" if self.errors else "ok",
            updated_at=utcnow(),
            feeds=self.feeds,
            errors=self.errors,
        )
        atomic_json(self.path, result)
        print(result["phase"], len(self.feeds), "sources", self.errors, flush=True)
        if self.errors:
            raise SystemExit(1)
