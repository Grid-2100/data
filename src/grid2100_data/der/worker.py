"""Immutable provider snapshots. Never print row contents or redirect URLs."""

import csv
import gzip
import hashlib
import json
import time
import zipfile
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from ..http import download, local_complete
from ..power.common import fetch, require, session
from ..state import canonical, utcnow
from ..storage import BudgetExceeded, StorageUnavailable, atomic_json, file_lock
from .sources import ODS, OFGEM, RER, discover, fit_pages, series_ids, source_key, station_url

LANE = "der"


def restricted(series):
    provider = series.split("/")[0]
    return (
        provider in {"ukpowernetworks", "electricitynorthwest", "ssen"}
        or series == "spenergynetworks/embedded-capacity-register"
    )


def key_path(series):
    return Path.home() / ".config/grid-2100" / (series.split("/")[0] + ".key")


def headers(series, url):
    if not restricted(series):
        return {}
    provider = series.split("/")[0]
    host = "data-api.ssen.co.uk" if provider == "ssen" else provider + ".opendatasoft.com"
    require(
        urlsplit(url).scheme == "https" and urlsplit(url).netloc == host, "Unexpected token origin"
    )
    path = key_path(series)
    require(
        not path.is_symlink()
        and path.owner() == Path.home().owner()
        and not path.stat().st_mode & 0o077,
        "Unsafe API key permissions",
    )
    key = path.read_text().strip()
    require(key and not any(c.isspace() for c in key), "Invalid API key")
    return {"Authorization": key if provider == "ssen" else "Apikey " + key}


def seed(state):
    today = datetime.now(UTC).date().isoformat()
    for row in state.db.execute(
        "SELECT id,payload,status FROM tasks WHERE lane=? AND status IN ('waiting_access','pending')",
        (LANE,),
    ).fetchall():
        series = json.loads(row["payload"])["series"]
        if restricted(series):
            waiting = not key_path(series).exists()
            if waiting != (row["status"] == "waiting_access"):
                state.update(
                    row["id"],
                    status="waiting_access" if waiting else "pending",
                    next_attempt=0,
                    error=None,
                    attempts=0,
                )
    for series in series_ids():
        if restricted(series) and not key_path(series).exists():
            continue
        period = today[:4] if series == "geofabrik" else today[:7]
        if series.split("/")[0] in ODS or series in ("nged", "desnz/repd", "desnz/heat-pumps"):
            day = datetime.fromisoformat(today)
            period = (day - timedelta(days=day.weekday())).date().isoformat()
        if series == "neso":
            period = today
        state.add(
            LANE, "der-index", 5 if series == "fit" else 1, dict(series=series, period=period)
        )


def service(spec):
    name = spec["series"].split("/")[0]
    if name == "pvlive":
        return "capacity" if "url" in spec else "sheffield"
    if name == "neso":
        return name
    return "der-" + name


def expand(state, spec, read):
    series = spec["series"]
    if series == "fit":
        pages = fit_pages(read)
        for page in sorted(pages):
            series = "fit/" + page.removeprefix(OFGEM + "/")
            # The URL identifies the original report. Recheck the most recent years.
            recent = page.endswith((spec["period"][:4], str(int(spec["period"][:4]) - 1)))
            state.add(
                LANE,
                "der-index",
                8 if recent else 30,
                dict(series=series, period=spec["period"] if recent else "archive"),
            )
        return dict(pages=len(pages))
    files = list(discover(series, spec["period"], read))
    require(files, "No matching resources")
    reuse = {}
    if series == "pvlive":
        for row in state.db.execute(
            "SELECT payload,result FROM tasks WHERE kind='pv-capacity' AND status='done'"
        ):
            reuse[json.loads(row["payload"])["url"]] = json.loads(row["result"])["manifest"]
    reused = []
    for item in files:
        if item["url"] in reuse:
            reused.append(reuse[item["url"]])
            continue
        priority = 3
        if series.startswith("fit/"):
            priority = 10 if spec["period"] != "archive" else 40
        if series == "geofabrik":
            priority = 12
        if series == "pvlive":
            priority = 15
        state.add(LANE, "der-file", priority, item)
    return dict(files=len(files), reused=reused)


def validate(path, spec):
    name = spec["filename"].lower()
    if name.endswith(".pbf"):
        with path.open("rb") as f:
            require(b"OSMHeader" in f.read(64), "Invalid OSM header")
            f.seek(0)
            # Published transport checksum. The transfer receipt separately stores SHA-256.
            require(
                hashlib.file_digest(f, "md5").hexdigest() == spec["md5"], "PBF checksum mismatch"
            )
        return {}
    if name.endswith((".xlsx", ".zip")):
        with zipfile.ZipFile(path) as z:
            require(
                0 < len(z.infolist()) < 5000 and sum(x.file_size for x in z.infolist()) < 4 << 30,
                "Oversized spreadsheet",
            )
            if name.endswith(".xlsx"):
                require(
                    "xl/workbook.xml" in z.namelist()
                    and any(f.startswith("xl/worksheets/sheet") for f in z.namelist()),
                    "Missing workbook",
                )
            require(z.testzip() is None, "Workbook CRC failure")
        return {}
    if name.endswith(".xls"):
        with path.open("rb") as f:
            require(
                f.read(8) == bytes.fromhex("d0cf11e0a1b11ae1") and path.stat().st_size > 4096,
                "Invalid XLS",
            )
        return {}
    if name.endswith(".csv.gz"):
        with gzip.open(path) as f:
            require(b"," in f.readline(65536), "Missing CSV header")
            size = 0
            while chunk := f.read(1 << 20):
                size += len(chunk)
                require(size < 4 << 30, "Oversized gzip")
            require(size, "Empty gzip")
        return dict(uncompressed_body_bytes=size)
    require(name.endswith(".csv"), "Unsupported file")
    portal = spec["series"].split("/")[0] in ODS
    sep = ";" if portal else ","
    with path.open(encoding="latin1", newline="") as f:
        reader = csv.reader(f, delimiter=sep)
        header = next(reader)
        require(len(header) >= 3 and "<html" not in header[0].lower(), "Invalid CSV header")
        if spec.get("scheme"):
            require("Station DNC in kW" in header, "Missing station capacity")
        rows = sum(1 for row in reader if len(row) > 1)
        require(rows and rows == spec.get("rows", rows), "Unexpected CSV record count")
    return dict(rows=rows, columns=len(header))


class EditionChanged(Exception):
    """The mutable portal now advertises a different export."""


def acquire(client, guard, state, task, read):
    spec = task["payload"]
    series = spec["series"]
    # Discovery date remains stable over retries, even across midnight.
    date = task["created_at"][:10]
    folder = series if not series.startswith("fit/") else "ofgem/fit/" + spec["edition"]
    if series == "stations":
        folder = "ofgem/stations"
    rel = f"electricity/history/{date}/{folder}/{source_key(spec)[:12]}-{spec['filename']}"
    target = guard.path("raw/" + rel)
    manifest = guard.path("manifests/" + rel + ".json")
    local = local_complete(target)
    portal = series.split("/")[0] in ODS
    url = None if local else spec["url"]
    if series == "stations" and not local:
        url = station_url(read(RER), spec["scheme"])
    result = {}

    def check_edition():
        current = next(discover(series, "", read))
        if current != spec:
            state.add(LANE, "der-file", 3, current)
            raise EditionChanged

    def check(path):
        # Before the complete receipt is made durable, including same-day changes.
        if portal and not local:
            check_edition()
        result.update(validate(path, spec))

    provider = service(spec)
    if portal and not local:
        check_edition()
    # The exclusive DER lane is the only ODS client. Its metadata reads already
    # take the provider lock and cannot recursively acquire it during validation.
    with (
        nullcontext() if portal or local else file_lock(state.root / f"locks/power-{provider}.lock")
    ):
        if not local and state.remaining(provider):
            raise TimeoutError("Provider cooldown")
        receipt = download(
            url,
            target,
            guard=guard,
            session=client,
            headers={} if local else headers(series, url),
            source_id=source_key(spec),
            validate=check,
            max_bytes=limit(spec),
        )
        if not local:
            time.sleep(1)
    guard.check()
    atomic_json(
        manifest,
        dict(
            raw="raw/" + rel,
            source=spec,
            receipt=receipt,
            validation=result,
            validated_at=utcnow(),
            provider_publication_time=None,
            forecast_reference_time=None,
            valid_time=None,
            redistribution="Review source terms and privacy before release",
        ),
    )
    if local and portal:
        # A changed or unavailable catalogue must not strand an older receipt.
        state.add(
            LANE, "der-index", 1, dict(series=series, period=date, recovered=source_key(spec))
        )
    return dict(manifest=str(manifest.relative_to(guard.root)), bytes=receipt["bytes"], **result)


def limit(spec):
    return (4096 if spec["series"] == "geofabrik" else 192) << 20


def run(guard, state):
    deadline = time.monotonic() + 900
    budget = 7 << 30
    health = state.root / "health-der.json"
    with session() as client:
        while time.monotonic() < deadline and (task := state.next(LANE)):
            spec = task["payload"]
            ident = task["id"]
            provider = service(spec)
            if delay := state.remaining(provider):
                state.update(ident, next_attempt=time.time() + delay)
                continue
            bound = limit(spec) if task["kind"] == "der-file" else 0
            if budget < bound:
                break
            guard.check()
            state.update(ident, status="running")
            atomic_json(health, dict(phase="backfill", updated_at=utcnow(), series=spec["series"]))

            def read(url):
                body, _ = fetch(client, guard, state, provider, url, limit=8 << 20)
                return body.decode("utf-8-sig")

            try:
                if task["kind"] == "der-index":
                    result = expand(state, spec, read)
                else:
                    result = acquire(client, guard, state, task, read)
                    budget -= result["bytes"]
            except EditionChanged:
                budget -= bound
                state.update(
                    ident, status="superseded", error="Portal edition changed during acquisition"
                )
            except (StorageUnavailable, BudgetExceeded):
                raise
            except Exception as exc:
                if isinstance(exc, OSError) and exc.errno:
                    raise
                guard.check()
                budget -= bound
                failed(state, task, exc)
            else:
                state.update(ident, status="done", result=canonical(result), error=None)
                print("verified", spec["series"], result.get("bytes", "index"), flush=True)
    counts = {r["status"]: r["count"] for r in state.counts(LANE)}
    phase = (
        "degraded" if counts.get("blocked") else "backfill" if counts.get("pending") else "complete"
    )
    atomic_json(health, dict(phase=phase, updated_at=utcnow(), counts=counts))


def failed(state, task, exc):
    n = task["attempts"] + 1
    delay = max(120 * 2 ** min(n, 6), getattr(exc, "retry_after", 0))
    if getattr(exc, "retry_after", 0):
        state.cooldown(service(task["payload"]), delay)
    message = type(exc).__name__
    if type(exc) is ValueError and str(exc) in {
        "Unexpected CSV record count",
        "No matching resources",
        "Missing CSV header",
        "Unexpected file name",
        "Invalid CSV header",
        "Invalid XLS",
        "PBF checksum mismatch",
        "Incomplete FiT index",
        "Missing public station download",
    }:
        message += " " + str(exc)
    print("failed", task["payload"]["series"], message, flush=True)
    state.update(
        task["id"],
        status="blocked" if n >= 5 else "pending",
        attempts=n,
        next_attempt=time.time() + delay,
        error=message,
    )
