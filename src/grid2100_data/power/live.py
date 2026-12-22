"""One poll. Archive each response and the first observation of each version per UTC day."""

import gzip
import hashlib
import json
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

FEEDS = ("pvlive", "INDO", "FUELINST", "NDF", "TSDF")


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
    except (ValueError, KeyError, TypeError, pl.exceptions.PolarsError) as exc:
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
    frame = pv_frame(doc, "gsp", 0) if feed == "pvlive" else elexon_frame(doc, feed)
    if feed == "pvlive":
        require(frame.height > 0, "Empty national estimate")
    if frame.height:
        column = "datetime_gmt" if feed == "pvlive" else "publishTime"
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
                    restored = finish(guard, pending, json.loads(pending.read_text()))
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
