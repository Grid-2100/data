"""Preserve settlement identifiers and derive UTC times across British clock changes."""

import re
import zipfile
from datetime import date

import polars as pl
import pyarrow as pa
import pyarrow.csv as csv
import pyarrow.parquet as pq

from ..http import digest_file
from ..storage import atomic_json
from .common import TIME, atomic_file, require, with_receipt


def settlement_times(df):
    day = pl.col("settlement_date")
    period = pl.col("settlement_period")

    def midnight(d):
        return (
            d.cast(pl.Datetime("us"))
            .dt.replace_time_zone("Europe/London")
            .dt.convert_time_zone("UTC")
        )

    start = midnight(day) + pl.duration(minutes=30 * (period - 1))
    end = start + pl.duration(minutes=30)
    require(
        df.select(
            ((period >= 1) & (end <= midnight(day + pl.duration(days=1)))).fill_null(False).all()
        ).item(),
        "Invalid local settlement date or period",
    )
    return df.with_columns(
        interval_start=start,
        interval_end=end,
        forecast_issue_time=pl.lit(None, dtype=TIME),
        provider_published_at=pl.lit(None, dtype=TIME),
    )


def demand(path, year):
    frame = pl.read_csv(path, infer_schema=False, null_values=["NULL", "NA", "N/A"])
    frame.columns = [k.strip().lower() for k in frame.columns]
    raw_date = pl.col("settlement_date").str.strip_chars()
    frame = frame.with_columns(
        settlement_date=pl.coalesce(
            raw_date.str.to_date(form, strict=False)
            for form in ("%Y-%m-%d", "%d/%m/%Y", "%d-%b-%y", "%d-%b-%Y")
        ),
        settlement_period=pl.col("settlement_period").cast(pl.Int64),
    )
    numeric = [
        k
        for k in frame.columns
        if k not in ("settlement_date", "settlement_period", "forecast_actual_indicator")
    ]
    frame = settlement_times(frame.with_columns(pl.col(numeric).cast(pl.Float64)))
    require(
        frame.height and frame["nd"].count() and frame["settlement_date"].dt.year().eq(year).all(),
        "Unexpected NESO year or demand",
    )
    return frame.sort("interval_start")


GP9_COLUMNS = [
    "Data Flow ID",
    "Flow Run Date",
    "GSP Group Id",
    "Settlement Date",
    "Settlement Run Type",
    "CDCA Run Number",
    "Date of Aggregation",
    "GSP Id",
    "Settlement Period",
    "Estimate Indicator",
    "Meter Volume",
    "Import/Export Indicator",
]


def flows(batch):
    frame = pl.from_arrow(batch)
    require(frame.columns == GP9_COLUMNS, "Unexpected GP9 schema")
    frame.columns = [k.lower().replace(" ", "_").replace("/", "_") for k in frame.columns]
    return settlement_times(
        frame.with_columns(
            pl.col("settlement_date", "flow_run_date", "date_of_aggregation").str.to_date("%Y%m%d"),
            pl.col("settlement_period").cast(pl.Int64),
            pl.col("meter_volume").cast(pl.Float64),
        )
    )


def gp9(guard, path, receipt, stem):
    """Stream compressed months through bounded Arrow batches. Never extract member paths."""
    months = {}
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        require(
            1 <= len(members) <= 12 and sum(i.file_size for i in members) < 6 << 30,
            "Unexpected GP9 archive size",
        )
        for member in members:
            match = re.fullmatch(r"GP9_(\d{6})\.csv", member.filename, re.I)
            require(match and match[1] not in months, "Unexpected GP9 member")
            month = match[1]
            target = guard.path(f"standardised/{stem}/{month}.parquet")
            marker = guard.path(f"manifests/{stem}/{month}.json")
            if marker.exists():
                import json

                record = json.loads(marker.read_text())
                require(
                    record["source_sha256"] == receipt["sha256"]
                    and digest_file(target) == record["sha256"],
                    "Invalid GP9 checkpoint",
                )
                months[month] = record
                continue
            rows = 0
            first, last = date.max, date.min
            with archive.open(member) as stream, atomic_file(target) as temp:
                reader = csv.open_csv(
                    stream,
                    read_options=csv.ReadOptions(use_threads=False, block_size=4 << 20),
                    convert_options=csv.ConvertOptions(
                        column_types={k: pa.string() for k in GP9_COLUMNS}
                    ),
                )
                with pq.ParquetWriter(
                    temp,
                    with_receipt(flows(reader.schema.empty_table()), receipt).to_arrow().schema,
                    compression="zstd",
                    write_page_checksum=True,
                ) as writer:
                    for batch in reader:
                        guard.check()
                        df = with_receipt(flows(batch), receipt)
                        first = min(first, df["settlement_date"].min())
                        last = max(last, df["settlement_date"].max())
                        rows += df.height
                        writer.write_table(df.to_arrow())
                check = pq.ParquetFile(temp, page_checksum_verification=True)
                require(
                    rows > 0 and sum(b.num_rows for b in check.iter_batches()) == rows,
                    "GP9 verification failed",
                )
            record = dict(
                rows=rows,
                first=str(first),
                last=str(last),
                source_sha256=receipt["sha256"],
                sha256=digest_file(target),
            )
            atomic_json(marker, record)
            months[month] = record
    return dict(months=months, rows=sum(x["rows"] for x in months.values()))
