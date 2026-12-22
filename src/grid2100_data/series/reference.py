"""Issue-dated snapshots for prices, regional calendars and retrospective policies."""

import hashlib
import io
import json
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import UTC, date, datetime, timedelta

import polars as pl

from ..power.common import fetch, require, session, stamp
from ..state import task_id
from .archive import Poll, read, store
from .history import FIRST_MONTH
from .prices import PRODUCTS, REGIONS

SCHOOL = "https://api.neso.energy/api/3/action/package_show?id=school-holiday-percentages"
ONS = "https://www.ons.gov.uk/economy/economicoutputandproductivity/output/datasets/systemaveragepricesapofgas"
IMRP = "https://dp.lowcarboncontracts.uk/api/3/action/datastore_search"
RESOURCE = "d0e58993-d8b2-4ab5-90e0-518b1e7b2f1e"
PAGE = 5000
OXFORD = "https://raw.githubusercontent.com/OxCGRT/covid-policy-dataset/main/data/subnat_fullwithnotes/OxCGRT_fullwithnotes_GBR_v1.csv"
BLOB = "c704ab803b59522c017f9aeb52defee569765d30"


def schools(body):
    df = pl.read_csv(
        body, schema_overrides={"Multiplier": pl.Float64, "School_Holiday": pl.Float64}
    )
    require(
        df.columns == ["Local_Authority", "Multiplier", "Date", "School_Holiday"],
        "School schema changed",
    )
    fmt = "%d/%m/%Y" if "/" in df["Date"][0] else "%Y-%m-%d"
    df = df.with_columns(
        pl.col("Date").str.to_date(fmt), is_total=pl.col("Local_Authority") == "Total"
    )
    local = df.filter(~pl.col("is_total"))
    total = df.filter(pl.col("is_total"))
    require(
        total.height > 0
        and local.height
        and not df.select("Date", "Local_Authority").is_duplicated().any(),
        "Missing total or duplicate school day",
    )
    require(
        df["School_Holiday"].is_between(0, 1).fill_null(False).all()
        and df["Multiplier"].is_between(0, 1).fill_null(False).all(),
        "Invalid school fraction",
    )
    agg = local.group_by("Date").agg(
        weight=pl.col("Multiplier").sum(),
        share=(pl.col("Multiplier") * pl.col("School_Holiday")).sum(),
    )
    joined = agg.join(total, on="Date")
    require(joined.height == total.height == agg.height, "School date mismatch")
    delta = (joined["School_Holiday"] - joined["share"]).abs().max()
    return df, dict(
        authorities=local["Local_Authority"].n_unique(),
        days=total.height,
        first=str(df["Date"].min()),
        last=str(df["Date"].max()),
        max_weight_error=(joined["weight"] - 1).abs().max(),
        max_share_error=delta,
    )


def policy(body):
    blob = hashlib.sha1(f"blob {len(body)}\0".encode() + body, usedforsecurity=False).hexdigest()
    require(blob == BLOB, "Review new Oxford edition before ingest")
    df = pl.read_csv(body, infer_schema=False).filter(
        pl.col("RegionCode").is_in(["UK_ENG", "UK_SCO", "UK_WAL"])
        & (pl.col("Jurisdiction") == "STATE_TOTAL")
    )
    df = df.with_columns(
        pl.col("Date").str.to_date("%Y%m%d"),
        pl.col("^C[0-9]+M_.*$", "^StringencyIndex_.*$").cast(pl.Float64),
    )
    require(
        df.height == 3288
        and df["Date"].min() == date(2020, 1, 1)
        and df["Date"].max() == date(2022, 12, 31)
        and not df.select("RegionCode", "Date").is_duplicated().any(),
        "Unexpected policy coverage",
    )
    return df, dict(git_blob=blob, days_per_nation=1096, retrospective=True)


def gas(body):
    """Only parse the published daily table. Preserve the workbook, including notes."""
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        require(sum(i.file_size for i in z.infolist()) < 32 << 20, "Unexpected workbook size")
        strings = ["".join(t.itertext()) for t in ET.fromstring(z.read("xl/sharedStrings.xml"))]
        for name in z.namelist():
            if not re.fullmatch(r"xl/worksheets/sheet\d+.xml", name):
                continue
            rows = ET.fromstring(z.read(name)).findall(".//{*}row")
            if len(rows) < 300:
                continue
            records = []
            for row in rows:
                cells = {}
                for cell in row.findall("{*}c"):
                    v = cell.findtext("{*}v")
                    if v is not None:
                        cells[cell.get("r").rstrip("0123456789")] = (
                            strings[int(v)] if cell.get("t") == "s" else v
                        )
                records.append(cells)
            header = " ".join(r.get("B", "") for r in records[:10]).lower().replace(",", "")
            if "sap actual day" not in header:
                continue

            def value(v):
                return None if v in (None, "[x]", "..", "") else float(v)

            data = [
                (
                    date(1899, 12, 30) + timedelta(days=int(r["A"])),
                    value(r.get("B")),
                    value(r.get("C")),
                )
                for r in records
                if re.fullmatch(r"4\d{4}", r.get("A", ""))
            ]
            df = pl.DataFrame(
                data,
                schema=dict(
                    gas_day=pl.Date, sap_p_per_kwh=pl.Float64, rolling_7d_p_per_kwh=pl.Float64
                ),
                orient="row",
            ).sort("gas_day")
            require(
                df.height > 300
                and df["gas_day"].min() == date(2018, 1, 1)
                and df["gas_day"].n_unique() == df.height
                and df["sap_p_per_kwh"].count() > 0,
                "Invalid gas series",
            )
            return df, dict(
                sheet=name,
                first=str(df["gas_day"].min()),
                last=str(df["gas_day"].max()),
                missing_dates=(df["gas_day"].max() - df["gas_day"].min()).days + 1 - df.height,
                missing_prices=df["sap_p_per_kwh"].null_count(),
            )
    raise ValueError("Daily SAP table not found")


def reference_price(body, offset):
    result = json.loads(body)["result"]
    df = pl.from_dicts(result["records"]).select(
        pl.col("_id").cast(pl.Int64),
        pl.col("IMRP_Date").str.slice(0, 10).str.to_date("%Y-%m-%d"),
        pl.col("Settlement_Period").cast(pl.Int64),
        pl.col("IMRP_Amount").cast(pl.Float64),
    )
    require(
        df.height == min(PAGE, result["total"] - offset)
        and df["_id"].is_sorted()
        and df["_id"].n_unique() == df.height,
        "Truncated or unordered IMRP page",
    )
    day = pl.col("IMRP_Date")
    start = day.cast(pl.Datetime("us")).dt.replace_time_zone("Europe/London").dt.convert_time_zone(
        "UTC"
    ) + pl.duration(hours=pl.col("Settlement_Period") - 1)
    df = df.with_columns(interval_start=start, interval_end=start + pl.duration(hours=1))
    require(
        df.select(
            (pl.col("interval_start").dt.convert_time_zone("Europe/London").dt.date() == day)
            .fill_null(False)
            .all()
        ).item(),
        "Invalid IMRP delivery hour",
    )
    return df, dict(
        total=result["total"],
        first_id=df["_id"].min(),
        last_id=df["_id"].max(),
        first=stamp(df["interval_start"].min()),
        last=stamp(df["interval_start"].max()),
        null_prices=df["IMRP_Amount"].null_count(),
    )


def product_info(body, product):
    obj = json.loads(body)
    require(obj["code"] == product, "Agile product identity changed")
    rows = []
    for k, rates in obj["single_register_electricity_tariffs"].items():
        for method, r in rates.items():
            require(r["code"] == f"E-1R-{product}-{k[1:]}", "Unexpected tariff code")
            rows.append(
                (product, k[1:], method, r["code"], obj["available_from"], obj["available_to"])
            )
    df = pl.DataFrame(
        rows,
        schema={
            k: pl.String
            for k in ("product", "region", "method", "tariff", "available_from", "available_to")
        },
        orient="row",
    )
    require(set(df["region"]) == set(REGIONS), "Unexpected tariff regions")
    return df, dict(areas=len(REGIONS))


def run(guard, state):
    poll = Poll(state, "reference")
    today = str(datetime.now(UTC).date())
    with session() as client:
        last_workbook = 0.0

        def capture(
            name,
            domain,
            path,
            dataset,
            provider,
            url,
            convert,
            extension="json",
            params=None,
            version=None,
        ):
            def action():
                nonlocal last_workbook
                previous = poll.feeds.get(name)
                key = f"{domain}/history/{today}/{path}"
                if previous:
                    item = read(guard.path(previous["manifest"]))
                    if (
                        item
                        and item["url"] == url
                        and item["parameters"] == (params or {})
                        and item.get("source_version") == version
                    ):
                        key = previous["manifest"].removeprefix("manifests/").removesuffix(".json")
                # Two distinct editions can arrive on the same UTC date.
                current = read(guard.path(f"manifests/{key}.json"))
                if current and (current["url"] != url or current.get("source_version") != version):
                    key += "-" + task_id(dataset, dict(url=url, version=version))[:12]
                if provider == "ons" and not current:
                    time.sleep(max(0, 12 - (time.monotonic() - last_workbook)))
                    last_workbook = time.monotonic()
                return store(
                    client,
                    guard,
                    state,
                    key=key,
                    dataset=dataset,
                    provider=provider,
                    url=url,
                    params=params,
                    convert=convert,
                    extension=extension,
                    fixed=True,
                    limit=8 << 20,
                    version=version,
                )

            return poll.check(name, action)

        def discover(name, fn):
            try:
                fn()
            except Exception as exc:
                poll.errors[name] = type(exc).__name__

        def school_files():
            resources = json.loads(fetch(client, guard, state, "neso", SCHOOL)[0])["result"][
                "resources"
            ]
            require(len(resources) >= 6, "Incomplete school list")
            for r in resources:
                match = re.fullmatch(r"School Holiday Percentages (\d{4})/(\d\d)", r["name"])
                require(
                    match and r["url"].startswith("https://api.neso.energy/"),
                    "Unexpected school metadata",
                )
                year = match[1] + "-" + match[2]
                capture(
                    "school-" + year,
                    "calendar",
                    "neso/school-holidays/" + year,
                    "neso-school-holidays",
                    "neso",
                    r["url"],
                    schools,
                    "csv",
                    version=r.get("last_modified") or today,
                )

        def workbooks():
            html = fetch(client, guard, state, "ons", ONS)[0].decode()
            links = re.findall(r'href="(/file\?uri=/economy/[^"]+\.xlsx)"', html)
            require(1 <= len(links) <= 20, "Unknown ONS release list")
            for u in links:
                edition = u.split("/")[-2]
                require(re.fullmatch(r"20\d\d", edition), "Unknown SAP edition")
                capture(
                    "gas-" + edition,
                    "gas",
                    f"ons/sap/{edition}",
                    "ons-gas-sap",
                    "ons",
                    "https://www.ons.gov.uk" + u,
                    gas,
                    "xlsx",
                )

        def pages():
            base = dict(resource_id=RESOURCE, sort="_id asc")
            count = json.loads(fetch(client, guard, state, "lccc", IMRP, dict(base, limit=1))[0])[
                "result"
            ]["total"]
            require(90000 <= count < 200000, "Unexpected IMRP total")
            for offset in range(0, count, PAGE):
                capture(
                    f"imrp-{offset}",
                    "electricity",
                    f"lccc/imrp/{offset:06}",
                    "lccc-imrp",
                    "lccc",
                    IMRP,
                    lambda b: reference_price(b, offset),
                    params=dict(base, limit=PAGE, offset=offset),
                    version=min(count, offset + PAGE),
                )

        discover("school-index", school_files)
        capture(
            "oxford",
            "calendar",
            "oxford/covid-gb-v1",
            "oxcgrt-gb-policies",
            "oxford",
            OXFORD,
            policy,
            "csv",
            version=BLOB,
        )
        discover("gas-index", workbooks)
        for product in FIRST_MONTH:
            capture(
                product,
                "electricity",
                "octopus/products/" + product,
                "octopus-agile-import",
                "octopus",
                PRODUCTS + product + "/",
                lambda b: product_info(b, product),
            )
        discover("imrp-index", pages)
    poll.finish()
