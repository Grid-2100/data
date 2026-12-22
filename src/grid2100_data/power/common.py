"""Shared public request limits and atomic, verified local storage."""

import gzip
import hashlib
import os
import time
from contextlib import contextmanager
from datetime import UTC, datetime

import polars as pl
import requests

from ..http import retry_seconds
from ..state import utcnow
from ..storage import file_lock, fsync_directory

PV = "https://api.pvlive.uk/pvlive/api/v4"
BMRS = "https://data.elexon.co.uk/bmrs/api/v1/datasets"
EXTRA = "capacity_mwp,installedcapacity_mwp,site_count,updated_gmt,uncertainty_mw,lcl_mw,ucl_mw,bias_error,stats_error"
TIME = pl.Datetime("us", "UTC")


def stamp(dt):
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def require(condition, message):
    if not condition:
        raise ValueError(message)


@contextmanager
def atomic_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    yield part
    with part.open("rb") as f:
        os.fsync(f.fileno())
    os.replace(part, path)
    fsync_directory(path.parent)


def parquet(path, frame):
    with atomic_file(path) as temp:
        frame.write_parquet(temp, compression="zstd", statistics=True)
        require(pl.read_parquet(temp).equals(frame), "Parquet read-back mismatch")


def session():
    client = requests.Session()
    client.trust_env = False
    client.headers["User-Agent"] = "Grid2100/1 (public GB electricity research)"
    return client


def fetch(client, guard, state, provider, url, params=None, limit=24 << 20):
    # One request at a time per provider across both timers. No credentials or paid endpoints.
    with file_lock(state.root / f"locks/power-{provider}.lock"):
        if state.remaining(provider) > 0:
            raise TimeoutError("Provider cooldown")
        guard.check()
        start = utcnow()
        with client.get(url, params=params, timeout=(8, 35), stream=True) as response:
            if response.status_code in (429, 503):
                state.cooldown(
                    provider, max(60, retry_seconds(response.headers.get("Retry-After", "300")))
                )
            response.raise_for_status()
            body = bytearray()
            for block in response.iter_content(256 << 10):
                require(len(body) + len(block) <= limit, "Response exceeds bound")
                body.extend(block)
            received = utcnow()
            require(response.status_code == 200 and body, "Missing or partial response")
            receipt = dict(
                url=url,
                parameters=params or {},
                request_started_at=start,
                received_at=received,
                bytes=len(body),
                sha256=hashlib.sha256(body).hexdigest(),
                etag=response.headers.get("ETag"),
                last_modified=response.headers.get("Last-Modified"),
            )
        time.sleep(0.6)
        return bytes(body), receipt


def save_gzip(path, body):
    with atomic_file(path) as temp:
        temp.write_bytes(gzip.compress(body, compresslevel=4, mtime=0))
        require(gzip.decompress(temp.read_bytes()) == body, "Raw read-back mismatch")


def pv_frame(doc, level, number):
    names = [k.lower() for k in doc["meta"]]
    id_col = level + "_id"
    require(
        set(names) == {id_col, "generation_mw", "datetime_gmt", *EXTRA.split(",")}
        and len(set(names)) == len(names),
        "Unexpected PV_Live fields",
    )
    schema = {
        k: (
            pl.Int64
            if k in [id_col, "site_count"]
            else pl.String
            if k.endswith("_gmt")
            else pl.Float64
        )
        for k in names
    }
    frame = pl.DataFrame(doc["data"], schema=schema, orient="row", strict=True)
    frame = frame.with_columns(
        pl.col("datetime_gmt", "updated_gmt").str.to_datetime(
            time_zone="UTC", time_unit="us", format="%+"
        )
    )
    require(
        frame.filter(pl.col(id_col).ne_missing(number)).is_empty()
        and frame["datetime_gmt"].null_count() == 0,
        "Incorrect PV_Live identity or time",
    )
    return frame.with_columns(
        interval_end=pl.col("datetime_gmt"),
        interval_start=pl.col("datetime_gmt") - pl.duration(minutes=30),
        provider_updated_at=pl.col("updated_gmt"),
        provider_published_at=pl.lit(None, dtype=TIME),
        forecast_issue_time=pl.lit(None, dtype=TIME),
    )


def with_receipt(frame, receipt):
    return frame.with_columns(
        received_at=pl.lit(datetime.fromisoformat(receipt["received_at"]), dtype=TIME),
        source_sha256=pl.lit(receipt["sha256"], dtype=pl.String),
    )
