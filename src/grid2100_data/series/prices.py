"""Preserve provider identity and interval semantics, including partial days."""

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import polars as pl

from ..power.common import BMRS, TIME, require, stamp
from .archive import store

REGIONS = "ABCDEFGHJKLMNP"
AGILE = "AGILE-24-10-01"
PRODUCTS = "https://api.octopus.energy/v1/products/"
N2EX = "https://api.neso.energy/datastore/dump/4f27eea5-7038-4f73-9740-e3e4ad47c26a"
LONDON = ZoneInfo("Europe/London")


def midnight(day):
    return datetime.combine(day, datetime.min.time(), tzinfo=LONDON).astimezone(UTC)


def interval_report(df, start, end, step=30):
    labels = df["interval_start"]
    if len(labels):
        require(
            labels.null_count() == 0
            and start <= labels.min()
            and labels.max() < end
            and (labels.dt.epoch("us") % (step * 60 * 1000000) == 0).all(),
            "Unexpected delivery interval",
        )
    expected = int((end - start).total_seconds() / (step * 60))
    return dict(
        start=stamp(start),
        end_exclusive=stamp(end),
        expected=expected,
        missing=expected - labels.n_unique(),
    )


def elexon(body, day, mid=False, days=1):
    doc = json.loads(body)
    rows = doc["data"]
    require(isinstance(rows, list), "Unexpected Elexon response")
    schema = dict(startTime=pl.String, settlementDate=pl.String, settlementPeriod=pl.Int64)
    if mid:
        schema.update(dataProvider=pl.String, price=pl.Float64, volume=pl.Float64)
        require(all(x["dataset"] == "MID" for x in rows), "Unexpected MID source")
    else:
        schema.update(
            createdDateTime=pl.String,
            systemSellPrice=pl.Float64,
            systemBuyPrice=pl.Float64,
            priceDerivationCode=pl.String,
            netImbalanceVolume=pl.Float64,
        )
        require(doc["metadata"]["datasets"] == ["DISEBSP"], "Unexpected system price source")
    require(all(set(schema) <= r.keys() for r in rows), "Elexon price schema changed")
    df = pl.from_dicts(rows, schema=schema).with_columns(
        pl.col("startTime").str.to_datetime(format="%+", time_zone="UTC").alias("interval_start"),
        pl.col("settlementDate").str.to_date("%Y-%m-%d"),
    )
    if not mid:
        df = df.with_columns(
            pl.col("createdDateTime")
            .str.to_datetime(format="%+", time_zone="UTC")
            .alias("provider_created_at")
        )
    df = df.with_columns(
        interval_end=pl.col("interval_start") + pl.duration(minutes=30),
        provider_published_at=pl.lit(None, dtype=TIME),
    )
    if mid:
        start = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
        end = start + timedelta(days=days)
        coverage = {
            key: interval_report(df.filter(pl.col("dataProvider") == key), start, end)
            for key in df["dataProvider"].unique()
        }
        ids = ["interval_start", "dataProvider"]
    else:
        start, end = midnight(day), midnight(day + timedelta(days=1))
        require(df["settlementDate"].eq(day).fill_null(False).all(), "Wrong settlement date")
        coverage = interval_report(df, start, end)
        ids = ["interval_start"]
    require(not df.select(ids).is_duplicated().any(), "Duplicate price identities")
    return df.sort(ids), coverage


def auction(body):
    df = pl.read_csv(body, schema_overrides={"Price": pl.Float64})
    require(
        df.columns == ["Date", "Delivery Period", "Price"] and df.height > 0, "N2EX schema changed"
    )
    df = df.with_columns(
        interval_start=pl.concat_str(
            pl.col("Date"), pl.col("Delivery Period").str.slice(0, 5), separator=" "
        ).str.to_datetime(format="%Y-%m-%d %H:%M", time_zone="UTC")
    ).sort("interval_start")
    df = df.with_columns(
        interval_end=pl.col("interval_start") + pl.duration(hours=1),
        provider_published_at=pl.lit(None, dtype=TIME),
    )
    require(df["interval_start"].n_unique() == df.height, "Duplicate N2EX hours")
    report = interval_report(df, df["interval_start"].min(), df["interval_end"].max(), 60)
    report["null_prices"] = df["Price"].null_count()
    return df, report


def agile(body, product, region, start, end):
    doc = json.loads(body)
    rows = doc["results"]
    require(not doc["next"] and len(rows) == doc["count"], "Incomplete Agile page")
    schema = dict(
        valid_from=pl.String,
        valid_to=pl.String,
        value_inc_vat=pl.Float64,
        value_exc_vat=pl.Float64,
        payment_method=pl.String,
    )
    require(all(set(schema) <= r.keys() for r in rows), "Agile schema changed")
    df = (
        pl.from_dicts(rows, schema=schema)
        .with_columns(
            interval_start=pl.col("valid_from").str.to_datetime(format="%+", time_zone="UTC"),
            interval_end=pl.col("valid_to").str.to_datetime(format="%+", time_zone="UTC"),
            region=pl.lit(region),
            product=pl.lit(product),
            provider_published_at=pl.lit(None, dtype=TIME),
        )
        .sort("interval_start")
    )
    require(
        ((df["interval_end"] - df["interval_start"]) == timedelta(minutes=30))
        .fill_null(False)
        .all(),
        "Unexpected Agile duration",
    )
    return df, interval_report(df, start, end)


def market(client, guard, state, kind, day, days=1, *, snapshot=None):
    mid = kind == "elexon-mid"
    if mid:
        start = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
        url = BMRS + "/MID"
        params = {"from": stamp(start), "to": stamp(start + timedelta(days=days, minutes=-30))}
    else:
        url = BMRS.removesuffix("/datasets") + f"/balancing/settlement/system-prices/{day}"
        params = {}

    return store(
        client,
        guard,
        state,
        key=f"electricity/live/{kind}"
        if snapshot is None
        else f"electricity/history/{snapshot}/elexon/{kind.removeprefix('elexon-')}/{day:%Y/%m/%d}",
        dataset=kind,
        provider="elexon",
        url=url,
        params=params,
        convert=lambda body: elexon(body, day, mid, days),
        fixed=snapshot is not None,
    )


def tariff(client, guard, state, product, region, start, end, *, snapshot=None):

    url = f"{PRODUCTS}{product}/electricity-tariffs/E-1R-{product}-{region}/standard-unit-rates/"
    return store(
        client,
        guard,
        state,
        key="electricity/live/octopus-agile-import"
        if snapshot is None
        else f"electricity/history/{snapshot}/octopus/{product}/{region}/{start:%Y/%m}",
        dataset="octopus-agile-import",
        provider="octopus",
        url=url,
        params=dict(period_from=stamp(start), period_to=stamp(end), page_size=1500),
        convert=lambda body: agile(body, product, region, start, end),
        fixed=snapshot is not None,
    )
