"""One bounded batch from a frozen, resumable public electricity snapshot."""

import gzip
import json
import re
import time
import zipfile
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlsplit

import polars as pl

from ..http import digest_file, download
from ..state import canonical, utcnow
from ..storage import BudgetExceeded, StorageUnavailable, atomic_json, file_lock
from . import frequency
from .common import EXTRA, PV, parquet, pv_frame, require, session, stamp, with_receipt
from .settlement import demand, gp9

LANE = "power-history"
NESO = "https://api.neso.energy/api/3/action/package_show?id="
SOURCES = {
    "demand": NESO + "historic-demand-data",
    "boundaries": NESO + "gis-boundaries-for-gb-grid-supply-points",
    "gsp": PV + "/gsp_list",
    "pes": PV + "/pes_list",
    "capacity": "https://api.pvlive.uk/capacity",
}


def seed(state, cutoff):
    for name, url in SOURCES.items():
        state.add(
            LANE,
            "power-index",
            0,
            dict(cutoff=cutoff, url=url, path=f"index/{name}.json", name=name),
        )
    for year in range(2020, min(2026, datetime.fromisoformat(cutoff).year) + 1):
        state.add(
            LANE,
            "gp9",
            100 + year - 2020,
            dict(
                cutoff=cutoff,
                url=f"https://www.elexon.co.uk/open-data/GP9_{year}.zip",
                path=f"gp9/{year}.zip",
            ),
        )


def expand(state, spec, doc):
    name = spec["name"]
    end = datetime.fromisoformat(spec["cutoff"])
    count = 0

    def add(kind, priority, url, path, **extra):
        nonlocal count
        state.add(LANE, kind, priority, dict(cutoff=spec["cutoff"], url=url, path=path, **extra))
        count += 1

    if name in ("demand", "boundaries"):
        for resource in doc["result"]["resources"]:
            url = resource["url"]
            require(url.startswith("https://api.neso.energy/dataset/"), "Unexpected NESO origin")
            if name == "demand":
                year = re.fullmatch(r"Historic Demand Data (\d{4})", resource["name"])
                if year:
                    add(
                        "neso-demand",
                        10 + int(year[1]) - 2001,
                        url,
                        f"neso/demand/{year[1]}.csv",
                        year=int(year[1]),
                    )
            else:
                filename = urlsplit(url).path.split("/")[-1]
                require(
                    re.fullmatch(r"[\w.-]+\.(zip|csv|geojson|txt)", filename),
                    "Unexpected boundary filename",
                )
                add("neso-gsp", 60, url, "neso/boundaries/" + filename)
        if name == "demand":
            require(count >= end.year - 2000, "Missing annual demand resources")
    elif name == "capacity":
        for edition, files in doc.items():
            for filename, url in files.items():
                if re.fullmatch(
                    r"\d{8}T\d{6}_capacity_by_\d{8}_GSP(?:_and_month(?:_and_system_size)?)?\.csv\.gz",
                    filename,
                ):
                    require(
                        re.fullmatch(r"\d{8}", edition)
                        and url
                        == "https://storage.googleapis.com/sheffieldsolarcapacity/"
                        + edition
                        + "/"
                        + filename,
                        "Unexpected capacity resource",
                    )
                    add("pv-capacity", 80, url, "pvlive/capacity/" + filename)
    else:
        require(doc["meta"][0] == name + "_id", "Unexpected PV_Live region list")
        for number, *_ in doc["data"]:
            require(isinstance(number, int) and number >= 0, "Invalid regional id")
            if number == 0 and name == "pes":
                continue
            for year in range(2013 if number == 0 else 2014, end.year + 1):
                start = datetime(year, 1, 1, tzinfo=UTC)
                stop = min(datetime(year + 1, 1, 1, tzinfo=UTC) - timedelta(minutes=30), end)
                window = dict(start=stamp(start), end=stamp(stop), extra_fields=EXTRA)
                url = f"{PV}/{name}/{number}?" + urlencode(window)
                priority = 40 if not number else 200 if name == "pes" else 300
                add(
                    "pv-national" if number == 0 else f"pv-{name}",
                    priority + year - 2013,
                    url,
                    f"pvlive/{name}/{number}/{year}.json",
                    level=name,
                    number=number,
                    start=window["start"],
                    end=window["end"],
                )
    require(count > 0, "Empty upstream index")
    return dict(tasks=count)


def validate_series(df, start, end):
    labels = df["interval_end"]
    require(
        not df.height
        or (
            labels.min() >= start
            and labels.max() <= end
            and (labels.dt.epoch("s") % 1800 == 0).all()
        ),
        "PV_Live time outside requested grid",
    )
    return int((end - start).total_seconds() / 1800) + 1 - labels.n_unique()


def convert(guard, state, kind, spec, path, stem, receipt):
    if kind == "frequency-index":
        return frequency.expand(state, spec, json.loads(path.read_bytes()))
    if kind in (frequency.MONTH, frequency.DAY):
        return frequency.convert(guard, kind, spec, path, stem, receipt)
    if kind == "power-index":
        return expand(state, spec, json.loads(path.read_bytes()))
    if kind == "gp9":
        return gp9(guard, path, receipt, stem)
    if kind == "neso-gsp":
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                require(
                    archive.namelist()
                    and sum(x.file_size for x in archive.infolist()) < 1 << 30
                    and archive.testzip() is None,
                    "Invalid boundaries ZIP",
                )
        elif path.suffix == ".geojson":
            require(json.loads(path.read_bytes())["features"], "Empty GeoJSON")
        else:
            require(
                path.stat().st_size > 0 and b"<html" not in path.read_bytes()[:1024].lower(),
                "Missing lookup",
            )
        return {}
    if kind == "neso-demand":
        df = demand(path, spec["year"])
        labels = df["interval_start"]
        start = datetime(spec["year"], 1, 1, tzinfo=UTC)
        gaps = int((labels.max() - start).total_seconds() / 1800) + 1 - labels.n_unique()
    elif kind == "pv-capacity":
        with gzip.open(path) as f:
            data = f.read((128 << 20) + 1)
        require(len(data) <= 128 << 20, "Oversized capacity CSV")
        df = pl.read_csv(data, infer_schema=False)
        require(df.height > 0 and df.width >= 2, "Empty capacity CSV")
        gaps = None
        labels = None
    else:
        df = pv_frame(json.loads(path.read_bytes()), spec["level"], spec["number"]).sort(
            "interval_end"
        )
        labels = df["interval_end"]
        gaps = validate_series(
            df, datetime.fromisoformat(spec["start"]), datetime.fromisoformat(spec["end"])
        )
        require(df.height or kind != "pv-national", "Empty national PV history")
    target = guard.path(f"standardised/{stem}.parquet")
    parquet(target, with_receipt(df, receipt))
    result = dict(rows=df.height, missing_intervals=gaps, sha256=digest_file(target))
    if labels is not None:
        result.update(
            first=stamp(labels.min()) if df.height else None,
            last=stamp(labels.max()) if df.height else None,
            duplicate_times=df.height - labels.n_unique(),
        )
    return result


def provider(url):
    host = urlsplit(url).hostname
    return {
        "api.pvlive.uk": "sheffield",
        "api.neso.energy": "neso",
        "data.elexon.co.uk": "elexon",
        "www.elexon.co.uk": "gp9",
        "storage.googleapis.com": "capacity",
    }[host]


def archive_path(spec):
    path = spec["path"]
    if path.startswith("pvlive/capacity/"):
        # A later release can contain a previously issued filename.
        edition, filename = urlsplit(spec["url"]).path.split("/")[-2:]
        require(
            re.fullmatch(r"\d{8}", edition) and path == "pvlive/capacity/" + filename,
            "Invalid edition",
        )
        if not filename.startswith(edition + "T"):
            path = f"pvlive/capacity/{edition}-{filename}"
    return f"electricity/history/{spec['cutoff'][:10]}/{path}"


def acquire(client, guard, state, task):
    spec = task["payload"]
    kind = task["kind"]
    url = spec["url"]
    service = provider(url)
    rel = archive_path(spec)
    path = guard.path("raw/" + rel)
    stem = rel.removesuffix(".gz").rsplit(".", 1)[0]
    if kind == "neso-gsp":
        stem = rel
    marker = guard.path(f"manifests/{stem}.json")
    with file_lock(state.root / f"locks/power-{service}.lock"):
        if state.remaining(service):
            raise TimeoutError("Provider cooldown")
        receipt = download(
            url, path, guard=guard, source_id=url, session=client, max_bytes=limit(kind)
        )
        time.sleep(1.1 if service == "neso" else 0.6)
    result = convert(guard, state, kind, spec, path, stem, receipt)
    guard.check()
    atomic_json(
        marker,
        dict(
            kind=kind,
            raw="raw/" + rel,
            request=spec,
            receipt=receipt,
            output=result,
            validated_at=utcnow(),
        ),
    )
    print(kind, spec["path"], result.get("rows", "validated"), flush=True)
    return dict(manifest=str(marker.relative_to(guard.root)))


def limit(kind):
    return {
        frequency.MONTH: 128,
        "gp9": 512,
        "neso-gsp": 100,
        "pv-capacity": 32,
        "power-index": 4,
    }.get(kind, 12) << 20


def run(guard, state):
    marker = guard.path("manifests/electricity/history/snapshot.json")
    if not marker.exists():
        now = datetime.now(UTC)
        atomic_json(
            marker,
            dict(cutoff=stamp(now.replace(minute=now.minute // 30 * 30, second=0, microsecond=0))),
        )
    cutoff = json.loads(marker.read_text())["cutoff"]
    seed(state, cutoff)
    drain(guard, state, LANE, cutoff, 12 << 30)


def run_frequency(guard, state):
    today = datetime.now(UTC).date().isoformat()
    drain(guard, state, frequency.LANE, today, 4 << 30)


def drain(guard, state, lane, cutoff, budget):
    start = time.monotonic()
    with session() as client:
        for _ in range(90):
            task = state.next(lane)
            if not task or time.monotonic() - start > 1500:
                break
            ident = task["id"]
            kind = task["kind"]
            service = provider(task["payload"]["url"])
            delay = state.remaining(service)
            if delay:
                state.update(ident, next_attempt=time.time() + delay)
                continue
            bound = 8 << 30 if kind == "gp9" else 4 * limit(kind)
            if budget < bound:
                break
            budget -= bound
            guard.check()
            state.update(ident, status="running")
            try:
                result = acquire(client, guard, state, task)
            except (StorageUnavailable, BudgetExceeded):
                raise
            except Exception as exc:
                guard.check()
                attempt = task["attempts"] + 1
                delay = max(getattr(exc, "retry_after", 0), 60 * 2 ** min(6, attempt))
                if getattr(exc, "retry_after", 0):
                    state.cooldown(service, delay)
                msg = type(exc).__name__
                if type(exc) is ValueError or type(exc).__module__.startswith("polars"):
                    msg += " " + str(exc)[:180]
                print(kind, task["payload"]["path"], msg, flush=True)
                state.update(
                    ident,
                    status="blocked" if attempt >= 5 else "pending",
                    attempts=attempt,
                    error=msg,
                    next_attempt=time.time() + delay,
                )
            else:
                state.update(ident, status="done", result=canonical(result), error=None)
            if kind == "gp9":
                break
            if service == "sheffield":
                time.sleep(1.5)
    counts = state.counts(lane)
    phase = (
        "degraded"
        if any(r["status"] == "blocked" for r in counts)
        else "backfill"
        if any(r["status"] != "done" for r in counts)
        else "complete"
    )
    atomic_json(
        state.root / f"health-{lane}.json",
        dict(phase=phase, updated_at=utcnow(), cutoff=cutoff),
    )
