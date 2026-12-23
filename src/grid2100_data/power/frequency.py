"""NESO monthly frequency, plus the Elexon interval before live polling began."""

import calendar
import json
import re
import zipfile
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import polars as pl

from ..http import digest_file
from .common import BMRS, TIME, parquet, require, stamp, with_receipt
from .live import rolling_frame

LANE = "power-frequency"
INDEX = "https://api.neso.energy/api/3/action/package_show?id=system-frequency-data"
MONTH = "neso-frequency"
DAY = "elexon-frequency"


def seed(state, today):
    state.add(
        LANE,
        "frequency-index",
        0,
        dict(cutoff=today, url=INDEX, path="index/system-frequency.json"),
    )


def expand(state, spec, doc):
    data = doc["result"]
    require(
        data["name"] == "system-frequency-data"
        and data["license_title"] == "NESO Open Data Licence",
        "Unexpected frequency catalogue or licence",
    )
    existing = {
        json.loads(row[0])["path"]
        for row in state.db.execute("SELECT payload FROM tasks WHERE lane=?", (LANE,))
    }
    latest = None
    for item in data["resources"]:
        url = item["url"]
        m = re.fullmatch(
            r"https://api\.neso\.energy/dataset/[a-f0-9-]+/resource/[a-f0-9-]+/download/f(?:new)?-(\d{4})-(\d{1,2})\.(csv|zip)",
            url,
        )
        require(m, "Unexpected NESO frequency URL")
        month = datetime(int(m[1]), int(m[2]), 1, tzinfo=UTC)
        require(item["name"].startswith(month.strftime("%B %Y")), "Frequency month mismatch")
        latest = max(latest or month, month)
        path = f"neso/frequency/{month:%Y/%m}.{m[3]}"
        if path not in existing:
            state.add(
                LANE,
                MONTH,
                100000 - month.year * 12 - month.month,
                dict(
                    cutoff=spec["cutoff"],
                    path=path,
                    url=url,
                    month=month.strftime("%Y-%m"),
                    resource_id=item["id"],
                    catalogue_modified=item.get("last_modified"),
                    licence=data["license_url"],
                ),
            )
    require(latest, "Empty frequency index")
    # Bridge the initial publication lag once. Subsequent days already have live polls.
    first = state.db.execute(
        "SELECT min(json_extract(payload,'$.cutoff')) FROM tasks WHERE lane=? AND kind='frequency-index'",
        (LANE,),
    ).fetchone()[0]
    day = (latest + timedelta(days=32)).replace(day=1)
    end = datetime.fromisoformat(first).replace(tzinfo=UTC)
    require((end - day).days <= 93, "Review unexpected NESO publication lag")
    while day < end:
        params = {
            "from": stamp(day),
            "to": stamp(day + timedelta(days=1, seconds=-15)),
            "format": "json",
        }
        state.add(
            LANE,
            DAY,
            10,
            dict(
                cutoff=first,
                path=f"elexon/freq/{day:%Y/%m/%d}.json",
                url=BMRS.removesuffix("/datasets") + "/system/frequency?" + urlencode(params),
                day=day.date().isoformat(),
            ),
        )
        day += timedelta(days=1)
    return dict(resources=len(data["resources"]), latest_month=latest.strftime("%Y-%m"))


def monthly(path, month):
    source = path
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            members = [
                m
                for m in archive.infolist()
                if m.filename.lower().endswith(".csv") and not m.filename.startswith("__MACOSX/")
            ]
            require(
                len(members) == 1 and members[0].file_size <= 128 << 20, "Unexpected frequency ZIP"
            )
            source = archive.read(members[0])
    df = pl.read_csv(source, schema_overrides={"dtm": pl.String, "f": pl.Float64})
    require(df.columns == ["dtm", "f"] and 0 < df.height <= 3_000_000, "Invalid frequency table")
    sample = df["dtm"][0]
    dt = pl.col("dtm").str
    if re.search(r" [+-]\d{4}$", sample):
        parsed = dt.to_datetime("%Y-%m-%d %H:%M:%S %z", time_zone="UTC", time_unit="us")
        clock = "explicit offset"
    else:
        fmt = "%d/%m/%Y" if "/" in sample else "%Y-%m-%d"
        # Some recent editions omit the clock at midnight. Require the
        # following second on that same date before expanding a date-only label.
        short = dt.len_bytes() == 10
        if df.select(short.any()).item():
            follows = pl.col("dtm").shift(-1) == pl.col("dtm") + " 00:00:01"
            require(
                df.select((~short | follows.fill_null(False)).all()).item(),
                "Ambiguous date-only frequency label",
            )
            dt = pl.when(short).then(pl.col("dtm") + " 00:00:00").otherwise(pl.col("dtm")).str
        parsed = dt.to_datetime(fmt + " %H:%M:%S", time_unit="us")
        clock = "unconfirmed" if month < "2020-01" else "GMT"
        if clock == "GMT":
            parsed = parsed.dt.replace_time_zone("UTC")
    df = df.select(parsed.alias("source_time"), pl.col("f").alias("frequency"))
    valid = pl.lit(None, dtype=TIME) if clock == "unconfirmed" else pl.col("source_time")
    return df.with_columns(valid_time=valid), clock


def _verified_utc(labels, start, end):
    # These files cover UTC months but display UK civil time without offsets.
    # Infer instants only when every row agrees, including the spring clock jump.
    utc = pl.datetime_range(start, end, interval="1s", closed="left", eager=True)
    local = utc.dt.convert_time_zone("Europe/London").dt.replace_time_zone(None)
    require(labels.equals(local), "Unexpected NESO civil time sequence")
    return utc


def convert(guard, kind, spec, path, stem, receipt):
    if kind == DAY:
        df = rolling_frame(json.loads(path.read_bytes()), "FREQ")
        labels = df["valid_time"]
        clock = "UTC"
        expected = 5760
        start = datetime.fromisoformat(spec["day"]).replace(tzinfo=UTC)
        end = start + timedelta(days=1)
    else:
        df, clock = monthly(path, spec["month"])
        labels = df["source_time"]
        infer = clock == "unconfirmed" and "2014-03" <= spec["month"] <= "2014-09"
        start = datetime.fromisoformat(spec["month"] + "-01")
        if infer or labels.dtype.time_zone:
            start = start.replace(tzinfo=UTC)
        expected = calendar.monthrange(start.year, start.month)[1] * 86400
        end = start + timedelta(seconds=expected)
        if infer:
            labels = _verified_utc(labels, start, end)
            df = df.with_columns(valid_time=labels)
            clock = "Europe/London inferred from complete UTC month"
    require(
        labels.null_count() == 0 and labels.min() >= start and labels.max() < end,
        "Out-of-window frequency data",
    )
    n = labels.n_unique()
    target = guard.path(f"standardised/{stem}.parquet")
    guard.check()
    parquet(target, with_receipt(df, receipt))
    return dict(
        rows=df.height,
        clock=clock,
        missing_intervals=expected - n,
        duplicate_times=df.height - n,
        implausible_or_missing=df.height - df["frequency"].is_between(45, 55).sum(),
        sha256=digest_file(target),
    )
