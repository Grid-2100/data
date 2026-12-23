"""One poll. Archive each response and the first observation of each version per UTC day."""

import gzip
import hashlib
import json
import zlib
from datetime import UTC, datetime, timedelta

import polars as pl

from ..state import utcnow
from ..storage import atomic_json
from .common import (
    BMRS,
    EXTRA,
    PV,
    TIME,
    fetch,
    parquet,
    pv_frame,
    require,
    save_gzip,
    session,
    stamp,
    with_receipt,
)

CAPTURE_ERRORS = (
    gzip.BadGzipFile,
    EOFError,
    zlib.error,
    ValueError,
    KeyError,
    TypeError,
    pl.exceptions.PolarsError,
)
ROLLING = {"FREQ": "/system/frequency", "rolling-demand": "/demand/outturn/summary"}
FEEDS = ("pvlive", "INDO", "FUELINST", "NDF", "TSDF", *ROLLING)


def rolling_frame(doc, feed):
    frequency = feed == "FREQ"
    if frequency:
        require(doc["metadata"]["datasets"] == ["FREQ"], "Wrong frequency dataset")
        doc = doc["data"]
    stamp_key, value, step = (
        ("measurementTime", "frequency", 15) if frequency else ("startTime", "demand", 300)
    )
    schema = {stamp_key: pl.String, value: pl.Float64}
    if not frequency:
        schema["recordType"] = pl.String
    require(
        isinstance(doc, list) and doc and all(set(row) == set(schema) for row in doc),
        "Invalid rolling response",
    )
    frame = pl.from_dicts(doc, schema=schema).with_columns(
        pl.col(stamp_key).str.to_datetime(format="%+", time_zone="UTC", time_unit="us")
    )
    times = frame[stamp_key]
    require(
        times.null_count() == 0
        and (times.dt.epoch("us") % (step * 1000000) == 0).all()
        and frame[value].is_finite().fill_null(False).all(),
        "Invalid rolling measurements",
    )
    return frame.with_columns(
        valid_time=pl.col(stamp_key),
        interval_end=pl.lit(None, dtype=TIME)
        if frequency
        else pl.col(stamp_key) + pl.duration(minutes=5),
        provider_published_at=pl.lit(None, dtype=TIME),
        forecast_issue_time=pl.lit(None, dtype=TIME),
    )


def elexon_frame(doc, code):
    require(isinstance(doc["data"], list), "Missing Elexon data")
    if not doc["data"]:
        return pl.DataFrame()
    ids = ["boundary"] if code in ("NDF", "TSDF") else ["fuelType"] if code == "FUELINST" else []
    value = "generation" if code == "FUELINST" else "demand"
    schema = dict(
        dataset=pl.String,
        publishTime=pl.String,
        startTime=pl.String,
        settlementDate=pl.String,
        settlementPeriod=pl.Int64,
    )
    schema.update({key: pl.String for key in ids})
    schema[value] = pl.Float64
    require(
        all(
            set(r) == set(schema) and r["dataset"] == code and r["publishTime"] and r["startTime"]
            for r in doc["data"]
        ),
        "Unexpected Elexon row",
    )
    df = pl.from_dicts(doc["data"], schema=schema).with_columns(
        pl.col("startTime", "publishTime").str.to_datetime(
            time_zone="UTC", time_unit="us", format="%+"
        ),
        pl.col("settlementDate").str.to_date(),
    )
    require(
        df["settlementPeriod"].is_between(1, 50).fill_null(False).all(), "Invalid settlement period"
    )
    return df.with_columns(
        provider_published_at=pl.col("publishTime"),
        forecast_issue_time=pl.lit(None, dtype=TIME),
        valid_time=pl.col("startTime"),
        interval_end=pl.lit(None, dtype=TIME)
        if code == "FUELINST"
        else pl.col("startTime") + pl.duration(minutes=30),
    )


def collect(client, guard, state, feed, now, previous):
    if feed == "pvlive":
        days = 2 if previous.get("sweep") == now.date().isoformat() else 30
        start = now - timedelta(days=days)
        url = PV + "/gsp/0"
        params = dict(start=stamp(start), end=stamp(now), extra_fields=EXTRA)
        provider = "sheffield"
    else:
        # Overlap to catch late publications. Recover up to 23 hours after downtime.
        last = datetime.fromisoformat(previous.get("end", stamp(now)))
        start = max(now - timedelta(hours=23), min(now, last) - timedelta(hours=1))
        params = dict(publishDateTimeFrom=stamp(start), publishDateTimeTo=stamp(now), format="json")
        url = BMRS + "/" + feed
        if feed in ROLLING:
            if not previous.get("end"):
                start = now - timedelta(hours=23)
            url = BMRS.removesuffix("/datasets") + ROLLING[feed]
            params = {"from": stamp(start), "to": stamp(now), "format": "json"}
        provider = "elexon"
    body, receipt = fetch(client, guard, state, provider, url, params)
    received = datetime.fromisoformat(receipt["received_at"])
    label = received.strftime("%Y/%m/%d/%H%M%S%f")
    stem = f"electricity/live/{feed.lower()}"
    raw = f"raw/{stem}/{label}.json.gz"
    receipt.update(
        feed=feed,
        raw=raw,
        validation="received",
        version="v4" if feed == "pvlive" else "v1",
        window_start=stamp(start),
        window_end=stamp(now),
    )
    pending = guard.path(f"manifests/{stem}/pending.json")
    atomic_json(pending, receipt)
    save_gzip(guard.path(raw), body)
    return finish(guard, pending, receipt)


def finish(guard, pending, receipt):
    feed = receipt["feed"]
    start = datetime.fromisoformat(receipt["window_start"])
    now = datetime.fromisoformat(receipt["window_end"])
    received = datetime.fromisoformat(receipt["received_at"])
    stem = f"electricity/live/{feed.lower()}"
    label = received.strftime("%Y/%m/%d/%H%M%S%f")
    manifest = guard.path(f"manifests/{stem}/{label}.json")
    path = guard.path(receipt["raw"])
    if not path.exists():
        # Power loss before the atomic rename. Preserve a gap marker and repoll.
        receipt.update(validation="interrupted_before_raw_commit")
        atomic_json(manifest, receipt)
        pending.unlink()
        return None
    try:
        body = gzip.decompress(path.read_bytes())
        require(hashlib.sha256(body).hexdigest() == receipt["sha256"], "Corrupt raw capture")
        publish(guard, receipt, body, feed, start, now, received, stem)
    except CAPTURE_ERRORS as exc:
        receipt.update(validation="failed", error=type(exc).__name__)
        atomic_json(manifest, receipt)
        pending.unlink()
        raise
    atomic_json(manifest, receipt)
    pending.unlink()
    return dict(
        end=stamp(now),
        received_at=receipt["received_at"],
        rows=receipt["rows"],
        added=receipt.get("added", 0),
        sweep=now.date().isoformat(),
    )


def publish(guard, receipt, body, feed, start, now, received, stem):
    doc = json.loads(body)
    if feed in ROLLING:
        frame = rolling_frame(doc, feed)
        column = "valid_time"
    else:
        frame = pv_frame(doc, "gsp", 0) if feed == "pvlive" else elexon_frame(doc, feed)
        column = "datetime_gmt" if feed == "pvlive" else "publishTime"
    if feed == "pvlive":
        require(frame.height > 0, "Empty national estimate")
    if frame.height:
        require(
            frame[column].min() >= start and frame[column].max() <= now, "Out-of-window response"
        )
        relative = f"standardised/{stem}/{received:%Y/%m/%d}.parquet"
        path = guard.path(relative)
        keys = frame.columns
        fresh = with_receipt(frame, receipt)
        prior = pl.read_parquet(path) if path.exists() else fresh.clear()
        combined = pl.concat([prior, fresh]).unique(subset=keys, keep="first", maintain_order=True)
        if combined.height > prior.height:
            guard.check()
            parquet(path, combined)
        receipt.update(parquet=relative, added=combined.height - prior.height)
    receipt.update(validation="passed", rows=frame.height)


def run(guard, state):
    path = state.root / "health-power-live.json"
    prior = json.loads(path.read_text())["feeds"] if path.exists() else {}
    feeds = {}
    errors = {}
    with session() as client:
        for feed in FEEDS:
            guard.check()
            feeds[feed] = prior.get(feed, {})
            try:
                pending = guard.path(f"manifests/electricity/live/{feed.lower()}/pending.json")
                if pending.exists():
                    try:
                        restored = finish(guard, pending, json.loads(pending.read_text()))
                    except CAPTURE_ERRORS as exc:
                        # Only move on once finish has preserved the failed receipt.
                        if pending.exists():
                            raise
                        errors[feed] = f"Failed replay: {type(exc).__name__}"
                        restored = None
                    if not restored:
                        errors.setdefault(feed, "Interrupted capture")
                    if restored:
                        feeds[feed] = restored
                feeds[feed] = collect(
                    client,
                    guard,
                    state,
                    feed,
                    datetime.now(UTC).replace(microsecond=0),
                    feeds[feed],
                )
            except Exception as exc:
                errors[feed] = type(exc).__name__
                if isinstance(exc, ValueError) and type(exc) is ValueError:
                    errors[feed] += " " + str(exc)[:90]
    result = dict(
        phase="degraded" if errors else "ok", updated_at=utcnow(), feeds=feeds, errors=errors
    )
    atomic_json(path, result)
    print(json.dumps(result), flush=True)
    if errors:
        raise SystemExit(1)
