"""Unmodified EUMETView WMS maps. One independent task per layer and UTC day."""

import hashlib
import io
import json
import math
import os
import re
import time
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import requests
import urllib3

from .http import TransientFailure, digest_file, retry_seconds
from .state import State, canonical, task_id, utcnow
from .storage import (
    ArchiveGuard,
    atomic_json,
    file_lock,
    fsync_directory,
    load_config,
    reserve_space,
    restrict_writes,
)

URL = "https://view.eumetsat.int/geoserver/ows"
LANE = "eumetview"
LIMIT = 1 << 20
# WMS GetCapabilities, 22 December 2026. All starts are midnight UTC.
LAYERS = {
    "mtg_fd:rgb_geocolour": ("2024-09-23", 10),
    "msg_fes:rgb_eview": ("2022-03-29", 15),
    "msg_fes:ir108": ("2020-09-01", 15),
    "msg_rss:rgb_natural_nrt": ("2020-08-01", 5),
    "msg_fes:rgb_natural": ("2020-09-01", 15),
}


class InvalidMap(Exception):
    """Protocol or integrity failure. Never turn these into coverage gaps."""


def map_parameters(bounds):
    north, west, south, east = bounds

    def project(lon, lat):
        return 6378137 * math.radians(lon), 6378137 * math.asinh(math.tan(math.radians(lat)))

    a, b = project(west, south)
    c, d = project(east, north)
    height = round(900 * (d - b) / (c - a))
    if not 1 <= height <= 4096:
        raise ValueError("Unsupported aspect ratio for this 900px map")
    return dict(
        SERVICE="WMS",
        VERSION="1.3.0",
        REQUEST="GetMap",
        CRS="EPSG:3857",
        BBOX=f"{a},{b},{c},{d}",
        WIDTH=900,
        HEIGHT=height,
        FORMAT="image/jpeg",
        STYLES="",
    )


def selected_time(params, warning):
    match = re.fullmatch(r"99 Nearest value used: time=(\S+) ISO8601 \(([^)]+)\)", warning)
    if not match or match[2] != params["LAYERS"]:
        raise InvalidMap("Unverified WMS layer or time header")
    try:
        selected = datetime.fromisoformat(match[1])
    except ValueError as exc:
        raise InvalidMap("Invalid WMS time") from exc
    if selected.tzinfo is None:
        raise InvalidMap("WMS time lacks offset")
    return selected


def inspect_jpeg(body, params):
    from PIL import Image

    try:
        with Image.open(io.BytesIO(body), formats=["JPEG"]) as image:
            if image.size != (params["WIDTH"], params["HEIGHT"]):
                raise InvalidMap("Unexpected JPEG dimensions")
            image.load()
            lo, hi = image.convert("L").getextrema()
            return "low_contrast" if hi - lo < 5 else "decoded"
    except (OSError, Image.DecompressionBombError) as exc:
        raise InvalidMap("Cannot decode JPEG") from exc


def get(client, guard, params):
    guard.check(reserve=LIMIT)
    wait = getattr(client, "next_start", 0) - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    client.next_start = time.monotonic() + 1
    try:
        with client.get(
            URL, params=params, timeout=(10, 35), stream=True, allow_redirects=False
        ) as r:
            if r.status_code in (401, 403, 429) or r.status_code >= 500:
                delay = 3600 if r.status_code in (401, 403) else 60
                raise TransientFailure(
                    f"HTTP {r.status_code}",
                    max(delay, retry_seconds(r.headers.get("Retry-After", ""))),
                )
            if r.status_code != 200:
                raise InvalidMap(f"Unexpected HTTP {r.status_code}")
            body = r.raw.read(LIMIT + 1, decode_content=True)
            if len(body) > LIMIT:
                raise InvalidMap("Oversized response")
            return body, r.headers
    except (requests.RequestException, urllib3.exceptions.HTTPError) as exc:
        raise TransientFailure(type(exc).__name__, 30) from exc


def latest_times(client, guard):
    body, _ = get(client, guard, dict(SERVICE="WMS", VERSION="1.3.0", REQUEST="GetCapabilities"))
    result = {}
    for node in ET.fromstring(body).findall(".//{*}Layer"):
        layer = node.findtext("{*}Name")
        if layer in LAYERS:
            times = node.findtext("{*}Dimension[@name='time']", "").split("/")
            if len(times) == 3 and times[2] == f"PT{LAYERS[layer][1]}M":
                result[layer] = datetime.fromisoformat(times[1])
    return result


def request_map(client, guard, params):
    body, headers = get(client, guard, params)
    now = utcnow()
    mime = headers.get("Content-Type", "").split(";")[0]
    if mime in ("text/xml", "application/xml", "application/vnd.ogc.se_xml"):
        if b"No nearest match found" in body:
            return None, dict(gap="no_match", checked_at=now)
        raise InvalidMap("Unexpected WMS exception")
    if mime != "image/jpeg":
        raise InvalidMap("Expected JPEG")
    selected = selected_time(params, headers.get("Warning", ""))
    if selected != datetime.fromisoformat(params["TIME"]):
        return None, dict(gap="substitution", checked_at=now, offered=selected.isoformat())
    return body, dict(
        received_at=now,
        selected_map_time=selected.isoformat(),
        quality=inspect_jpeg(body, params),
        bytes=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
    )


def verify(path, entry):
    if (
        not path.is_file()
        or path.stat().st_size != entry["bytes"]
        or digest_file(path) != entry["sha256"]
    ):
        raise InvalidMap("Stored JPEG does not match receipt")


class Day:
    """A small map-time index. One pending receipt covers the atomic image rename."""

    def __init__(self, guard, region, layer, day):
        self.guard = guard
        self.day = day
        self.layer = layer
        self.base = Path("eumetsat/eumetview") / region.name
        rel = self.base / layer.replace(":", "-") / day.strftime("%Y/%m/%d")
        self.folder = Path("raw") / rel
        self.index = guard.path(Path("manifests") / rel.with_suffix(".json"))
        self.pending = self.index.with_suffix(".pending")
        self.params = dict(map_parameters(region.bounds), LAYERS=layer)
        self.header = dict(
            dataset="eumetview-gb-large" if region.name == "gb_large" else "eumetview",
            source=URL,
            region=region.descriptor(),
            params=self.params,
            day=day.isoformat(),
            step_minutes=LAYERS[layer][1],
            licence="CC-BY-4.0",
            attribution="EUMETSAT Meteosat via EUMETView. GB crop and Web Mercator."
            if region.name == "gb_large"
            else "EUMETSAT Meteosat via EUMETView. Regional crop and Web Mercator.",
            observation_time=None,
            provider_published_at=None,
            forecast_reference_time=None,
        )
        self.slots = {}
        if self.index.exists():
            saved = json.loads(self.index.read_text())
            self.slots = saved.pop("slots")
            if saved != self.header:
                raise InvalidMap("Archive selection changed")
        if self.pending.exists():
            self.finish(json.loads(self.pending.read_text()))

    def save(self, stamp, entry):
        self.guard.check()
        self.slots[stamp] = entry
        atomic_json(self.index, dict(self.header, slots=self.slots))

    def finish(self, pending):
        stamp, entry = pending["stamp"], pending["entry"]
        path = self.guard.path(entry["path"])
        part = path.with_suffix(".part")
        if not path.exists():
            verify(part, entry)
            os.replace(part, path)
            fsync_directory(path.parent)
        else:
            verify(path, entry)
        self.save(stamp, entry)
        self.pending.unlink()
        fsync_directory(self.index.parent)

    def pilot(self, stamp):
        if self.base.name != "gb_large" or stamp[:10] not in ("2025-01-24", "2025-06-21"):
            return None
        name = f"{stamp[11:16].replace(':', '')}-{self.layer.replace(':', '-')}"
        stem = self.base / "pilot-2026-12-22" / stamp[:10] / name
        receipt = self.guard.path("manifests" / stem.with_suffix(".json"))
        if not receipt.exists():
            return None
        old = json.loads(receipt.read_text())
        params = dict(self.params, TIME=stamp)
        if (
            old["params"] != params
            or old["url"] != URL
            or old["path"] != str("raw" / stem.with_suffix(".jpg"))
            or selected_time(params, old["warning"]) != datetime.fromisoformat(stamp)
        ):
            raise InvalidMap("Pilot identity mismatch")
        verify(self.guard.path(old["path"]), old)
        return dict(
            quality="decoded",
            **{k: old[k] for k in ("path", "sha256", "bytes", "received_at", "selected_map_time")},
        )

    def capture(self, client, stamp):
        old = self.slots.get(stamp)
        if old and "path" in old:
            return
        pilot = self.pilot(stamp)
        if pilot:
            self.save(stamp, pilot)
            return
        rel = self.folder / (stamp[11:16].replace(":", "") + ".jpg")
        path = self.guard.path(rel)
        if path.exists():
            raise InvalidMap("Unreceipted image, inspect before retry")
        body, entry = request_map(client, self.guard, dict(self.params, TIME=stamp))
        if body is None:
            self.save(stamp, entry)
            return
        for prior in self.slots.values():
            if prior.get("sha256") == entry["sha256"]:
                verify(self.guard.path(prior["path"]), prior)
                self.save(stamp, dict(entry, path=prior["path"], repeated=True))
                return
        self.guard.check(reserve=LIMIT)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".part").open("wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        fsync_directory(path.parent)
        pending = dict(stamp=stamp, entry=dict(entry, path=str(rel)))
        atomic_json(self.pending, pending)
        self.finish(pending)


def seed(state, region, today):
    """Queue missing days, including the open UTC day. One transaction even on first run."""
    now = utcnow()
    records = []
    existing = set()
    for row in state.db.execute("SELECT payload FROM tasks WHERE lane=?", (LANE,)):
        payload = json.loads(row[0])
        if payload["region"] != region.descriptor():
            raise ValueError("Use separate state for a different EUMETView region")
        existing.add((payload["layer"], payload["day"]))
    for rank, (layer, (start, _)) in enumerate(LAYERS.items()):
        day = date.fromisoformat(start)
        while day <= today:
            if (layer, day.isoformat()) not in existing:
                payload = dict(region=region.descriptor(), day=day.isoformat(), layer=layer)
                records.append(
                    (
                        task_id(LANE, payload),
                        LANE,
                        LANE,
                        rank - 10 * day.toordinal(),
                        canonical(payload),
                        now,
                        now,
                    )
                )
            day += timedelta(days=1)
    with state.db:
        state.db.executemany(
            """INSERT OR IGNORE INTO tasks
            (id,lane,kind,priority,payload,status,created_at,updated_at)
            VALUES(?,?,?,?,?,'pending',?,?)""",
            records,
        )


def process_day(archive, client, now, last, deadline):
    step = archive.header["step_minutes"]
    midnight = datetime.combine(archive.day, datetime.min.time(), UTC)
    end = midnight + timedelta(days=1)
    recent = now < end + timedelta(days=1)
    quota = 10 if recent else 48
    # Round-robin batches, newest first. Never poll a future or unpublished slot.
    for minute in reversed(range(0, 1440, step)):
        dt = midnight + timedelta(minutes=minute)
        if dt > min(last, now):
            continue
        stamp = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        old = archive.slots.get(stamp)
        if old:
            if "path" in old:
                continue
            # Check late arrivals again, including one final pass after the day settles.
            checked = datetime.fromisoformat(old["checked_at"])
            if checked >= end + timedelta(days=1) or (
                recent and now - checked < timedelta(hours=2)
            ):
                continue
        if not quota or time.monotonic() >= deadline:
            return 120 if recent else 1
        archive.capture(client, stamp)
        quota -= 1
    if last < end - timedelta(minutes=step) or now < end:
        return 180
    if recent and any("gap" in item for item in archive.slots.values()):
        return 7200
    if len(archive.slots) != 1440 // step:
        raise InvalidMap("Incomplete day index")
    for entry in archive.slots.values():
        if "path" in entry:
            verify(archive.guard.path(entry["path"]), entry)
    return 0


def summary(day):
    return dict(
        images=sum("path" in v for v in day.slots.values()),
        gaps=sum("gap" in v for v in day.slots.values()),
        latest=max((t for t, v in day.slots.items() if "path" in v), default=None),
    )


def run(state, guard, client, region):
    deadline = time.monotonic() + 240
    now = datetime.now(UTC)
    health = state.root / "health-eumetview.json"
    errors = {}

    def beat(phase, **details):
        atomic_json(health, dict(phase=phase, updated_at=utcnow(), errors=errors, **details))

    seed(state, region, now.date())
    if state.remaining(LANE):
        beat("degraded", cooldown=state.remaining(LANE))
        return
    beat("starting")
    try:
        latest = latest_times(client, guard)
    except ET.ParseError as exc:
        raise InvalidMap("Invalid WMS capabilities") from exc
    for layer in LAYERS:
        if layer not in latest or now - latest[layer] > timedelta(hours=3):
            errors[layer] = "missing or stale WMS watermark"
    while time.monotonic() < deadline and (task := state.next(LANE)):
        payload = task["payload"]
        layer = payload["layer"]
        ident = task["id"]
        day = date.fromisoformat(payload["day"])
        state.update(ident, status="running")
        beat("acquiring", day=payload["day"], layer=layer)
        try:
            archive = Day(guard, region, layer, day)
            # A missing capabilities entry must not hide a product outage.
            last = latest.get(layer, now - timedelta(days=1))
            delay = process_day(archive, client, now, last, deadline)
        except (InvalidMap, TransientFailure, json.JSONDecodeError) as exc:
            attempts = task["attempts"] + 1
            errors[layer] = str(exc)
            backoff = max(60 * 2**attempts, getattr(exc, "retry_after", 0))
            state.update(
                ident,
                status="blocked" if attempts >= 5 else "pending",
                attempts=attempts,
                error=str(exc),
                next_attempt=time.time() + backoff,
            )
            print("failed", layer, day, exc, flush=True)
            if isinstance(exc, TransientFailure):
                raise
            continue
        result = summary(archive)
        state.update(
            ident,
            status="pending" if delay else "done",
            result=canonical(result),
            error=None,
            attempts=0,
            next_attempt=time.time() + delay,
        )
        print(layer, day, result, "continue" if delay else "finished", flush=True)
    beat("degraded" if errors else "ok", advertised={k: v.isoformat() for k, v in latest.items()})


def main():
    config = load_config()
    flags = config["acquisition"]
    if not flags["bulk_downloads_enabled"] or any(
        flags[k] for k in ("paid_access_allowed", "requester_pays_allowed", "cloud_compute_allowed")
    ):
        raise SystemExit("Requires free-only acquisition configuration")
    root = Path(config["state_root"])
    os.umask(0o027)
    with closing(ArchiveGuard(config)) as guard:
        restrict_writes([guard.fd, root])
        from .regions import region

        with file_lock(root / f"locks/{LANE}.lock", blocking=False), requests.Session() as client:
            client.trust_env = False
            client.headers["User-Agent"] = "Grid2100/1 (GB satellite imagery research)"
            state = State(root)
            state.recover(LANE)
            try:
                reserve_space(state, guard, LANE, 512 << 20)
                run(state, guard, client, region(config))
            except TransientFailure as exc:
                state.cooldown(LANE, exc.retry_after)
                atomic_json(
                    root / "health-eumetview.json",
                    dict(phase="degraded", updated_at=utcnow(), error=str(exc)),
                )
                print("provider cooldown", exc, exc.retry_after, flush=True)
            except Exception as exc:
                atomic_json(
                    root / "health-eumetview.json",
                    dict(phase="failed", updated_at=utcnow(), error=type(exc).__name__),
                )
                raise
            finally:
                with state.db:
                    state.db.execute("DELETE FROM reservations WHERE lane=?", (LANE,))


if __name__ == "__main__":
    main()
