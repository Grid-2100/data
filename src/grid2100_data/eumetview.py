"""Unmodified EUMETView WMS maps. One independent task per layer and UTC day."""

import hashlib
import io
import json
import math
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import requests
import urllib3

from .eumetview_trial import Trial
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


class BatchEnded(Exception):
    """No further requests may start this batch."""


class ProviderPause(TransientFailure):
    def __init__(self, response):
        self.status = response.status_code
        retry = response.headers.get("Retry-After", "")
        self.throttled = self.status in (401, 403, 429)
        minimum = 3600 if self.status in (401, 403) else 60
        super().__init__(f"HTTP {self.status}", max(minimum, retry_seconds(retry)))


class Batch:
    """One start gate for capabilities and all maps. Only the owner thread writes data."""

    def __init__(self, state, guard, stack):
        self.guard = guard
        self.stack = stack
        self.local = threading.local()
        self.lock = threading.Lock()
        self.trial = Trial(state.root)
        now = time.time()
        self.record = self.trial.active(now)
        self.workers = 2 if self.trial.parallel(now) else 1
        self.deadline = time.monotonic() + 240
        if self.record:
            self.deadline = min(self.deadline, time.monotonic() + self.trial.end - now)
        self.last = None
        # A previous process may have just exited. The lane lock spans this wait.
        self.next_start = time.monotonic() + 1
        self.in_flight = 0
        self.stop = threading.Event()
        self.failure = None
        self.pool = stack.enter_context(ThreadPoolExecutor(max_workers=self.workers))

    def begin(self):
        while True:
            if self.stop.wait(max(0, self.next_start - time.monotonic())):
                raise BatchEnded
            self.guard.check(reserve=LIMIT)
            with self.lock:
                if self.stop.is_set():
                    raise BatchEnded
                now = time.monotonic()
                if now >= self.next_start:
                    if now >= self.deadline or (self.record and not self.trial.active(time.time())):
                        raise BatchEnded
                    self.in_flight += 1
                    if self.record:
                        stats = self.trial.data
                        stats["requests"] += 1
                        stats["overlaps"] += int(self.in_flight > 1)
                        stats["peak"] = max(stats["peak"], self.in_flight)
                        if self.last is not None:
                            stats["min_spacing_s"] = min(
                                stats["min_spacing_s"] or math.inf, now - self.last
                            )
                    self.last = now
                    self.next_start = now + 1.01
                    return

    def fetch(self, params):
        if not hasattr(self.local, "session"):
            with self.lock:
                session = self.stack.enter_context(requests.Session())
                session.trust_env = False
                session.headers["User-Agent"] = "Grid2100/1 (GB satellite imagery research)"
                self.local.session = session
        self.begin()
        status = "200"
        try:
            return get(self.local.session, params)
        except Exception as exc:
            if isinstance(exc, TransientFailure):
                self.stop.set()
            status = str(exc.status) if isinstance(exc, ProviderPause) else type(exc).__name__
            with self.lock:
                if isinstance(exc, TransientFailure):
                    if not self.failure or exc.retry_after > self.failure.retry_after:
                        self.failure = exc
                    if isinstance(exc, ProviderPause) and self.record:
                        # Persist before waiting for the other response. Even a hard
                        # kill between HTTP 429 and the queue update must honour it.
                        stats = self.trial.data
                        stats["pause_until"] = max(
                            stats.get("pause_until", 0), time.time() + exc.retry_after
                        )
                        if exc.throttled:
                            stats.setdefault("fallback_at", utcnow())
                            stats.setdefault("fallback_reason", str(exc))
                        else:
                            # A 503 also occurs during ordinary serial operation.
                            # Keep a serial recovery period after the requested pause.
                            stats["serial_until"] = stats["pause_until"] + 600
                        self.trial.save()
            raise
        finally:
            with self.lock:
                self.in_flight -= 1
                if self.record:
                    counts = self.trial.data["http"]
                    counts[status] = counts.get(status, 0) + 1
                    if status != "200":
                        self.trial.data["errors"] += 1

    def stored(self, entry):
        if self.record:
            with self.lock:
                self.trial.data["gaps" if "gap" in entry else "images"] += 1
                self.trial.data["jpeg_bytes"] += entry.get("bytes", 0)

    def checkpoint(self):
        if self.record:
            with self.lock:
                self.trial.save()


def get(client, params):
    try:
        with client.get(
            URL, params=params, timeout=(10, 35), stream=True, allow_redirects=False
        ) as r:
            if (
                r.status_code in (401, 403, 429)
                or r.status_code >= 500
                or (r.status_code != 200 and "Retry-After" in r.headers)
            ):
                raise ProviderPause(r)
            if r.status_code != 200:
                raise InvalidMap(f"Unexpected HTTP {r.status_code}")
            body = r.raw.read(LIMIT + 1, decode_content=True)
            if len(body) > LIMIT:
                raise InvalidMap("Oversized response")
            return body, r.headers
    except (requests.RequestException, urllib3.exceptions.HTTPError) as exc:
        raise TransientFailure(type(exc).__name__, 30) from exc


def latest_times(client):
    body, _ = client.fetch(dict(SERVICE="WMS", VERSION="1.3.0", REQUEST="GetCapabilities"))
    result = {}
    for node in ET.fromstring(body).findall(".//{*}Layer"):
        layer = node.findtext("{*}Name")
        if layer in LAYERS:
            times = node.findtext("{*}Dimension[@name='time']", "").split("/")
            if len(times) == 3 and times[2] == f"PT{LAYERS[layer][1]}M":
                result[layer] = datetime.fromisoformat(times[1])
    return result


def request_map(client, params):
    body, headers = client.fetch(params)
    now = utcnow()
    mime = headers.get("Content-Type", "").split(";")[0]
    if mime in ("text/xml", "application/xml", "application/vnd.ogc.se_xml"):
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise InvalidMap("Malformed WMS exception") from exc
        if (
            root.tag.split("}")[-1] == "ServiceExceptionReport"
            and len(root) == 1
            and root[0].tag.split("}")[-1] == "ServiceException"
            and "No nearest match found" in (root[0].text or "")
        ):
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


def instant(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise InvalidMap("Missing timestamp offset")
    return dt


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
        try:
            if self.index.exists():
                saved = json.loads(self.index.read_text())
                self.slots = saved.pop("slots")
                if saved != self.header or not isinstance(self.slots, dict):
                    raise InvalidMap("Archive selection changed")
                for stamp, entry in self.slots.items():
                    self.validate(stamp, entry)
            if self.pending.exists():
                self.finish(json.loads(self.pending.read_text()))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise InvalidMap("Malformed daily index or receipt") from exc

    def image_path(self, stamp):
        return self.folder / (stamp[11:16].replace(":", "") + ".jpg")

    def validate(self, stamp, entry, *, pending=False):
        dt = instant(stamp)
        if (
            dt.date() != self.day
            or dt.minute % self.header["step_minutes"]
            or stamp != dt.strftime("%Y-%m-%dT%H:%M:00Z")
            or not isinstance(entry, dict)
        ):
            raise InvalidMap("Off-grid map time or invalid entry")
        if "gap" in entry:
            instant(entry["checked_at"])
            if pending or "path" in entry or "selected_map_time" in entry:
                raise InvalidMap("Conflicting gap receipt")
            if entry["gap"] == "substitution" and instant(entry["offered"]) != dt:
                return
            if entry["gap"] == "no_match" and "offered" not in entry:
                return
            raise InvalidMap("Unknown gap or invalid substitution")
        instant(entry["received_at"])
        if (
            instant(entry["selected_map_time"]) != dt
            or type(entry["bytes"]) is not int
            or not 0 < entry["bytes"] <= LIMIT
            or not re.fullmatch("[0-9a-f]{64}", entry["sha256"])
            or entry["quality"] not in ("decoded", "low_contrast")
        ):
            raise InvalidMap("Invalid map receipt")
        if "repeated" in entry:
            # Its owner must independently pass the path and receipt checks.
            if (
                not pending
                and entry["repeated"] is True
                and any(
                    "repeated" not in owner
                    and "path" in owner
                    and all(owner[k] == entry[k] for k in ("path", "sha256", "bytes"))
                    for owner in self.slots.values()
                )
            ):
                return
        elif entry["path"] == str(self.image_path(stamp)):
            return
        elif not pending and entry == self.pilot(stamp):
            return
        raise InvalidMap("Invalid image path")

    def save(self, stamp, entry):
        self.guard.check()
        self.slots[stamp] = entry
        atomic_json(self.index, dict(self.header, slots=self.slots))

    def finish(self, pending):
        stamp, entry = pending["stamp"], pending["entry"]
        self.validate(stamp, entry, pending=True)
        previous = self.slots.get(stamp)
        if previous and "path" in previous and previous != entry:
            raise InvalidMap("Conflicting pending receipt")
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

    def prepare(self, stamp):
        old = self.slots.get(stamp)
        if old and "path" in old:
            return
        pilot = self.pilot(stamp)
        if pilot:
            self.save(stamp, pilot)
            return
        rel = self.image_path(stamp)
        path = self.guard.path(rel)
        if path.exists():
            raise InvalidMap("Unreceipted image, inspect before retry")
        return rel

    def store(self, stamp, rel, body, entry):
        path = self.guard.path(rel)
        if path.exists():
            raise InvalidMap("Unexpected image appeared during transfer")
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


def capture(archive, client, stamps):
    """Bound outstanding bodies to two. Drain siblings before leaving the day."""
    pending = {}
    todo = iter(stamps)
    error = None
    try:
        while True:
            while not error and len(pending) < client.workers:
                stamp = next(todo, None)
                if stamp is None:
                    break
                rel = archive.prepare(stamp)
                if rel is not None:
                    params = dict(archive.params, TIME=stamp)
                    pending[client.pool.submit(request_map, client, params)] = stamp, rel
            if not pending:
                break
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                stamp, rel = pending.pop(future)
                try:
                    body, entry = future.result()
                except (TransientFailure, InvalidMap, BatchEnded) as exc:
                    if error is None or isinstance(error, BatchEnded):
                        error = exc
                    continue
                archive.store(stamp, rel, body, entry)
                client.stored(entry)
    finally:
        for future in pending:
            future.cancel()
        if pending:
            wait(pending)
        client.checkpoint()
    if client.failure:
        raise client.failure
    if error:
        raise error


def process_day(archive, client, now, last):
    step = archive.header["step_minutes"]
    midnight = datetime.combine(archive.day, datetime.min.time(), UTC)
    end = midnight + timedelta(days=1)
    recent = now < end + timedelta(days=1)
    quota = 10 if recent else 48
    stamps = []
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
        stamps.append(stamp)
        if len(stamps) > quota:
            break
    try:
        capture(archive, client, stamps[:quota])
    except BatchEnded:
        client.deadline = 0
        return 1
    if len(stamps) > quota:
        return 120 if recent else 1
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
    now = datetime.now(UTC)
    health = state.root / "health-eumetview.json"
    errors = {}

    def beat(phase, **details):
        atomic_json(health, dict(phase=phase, updated_at=utcnow(), errors=errors, **details))

    seed(state, region, now.date())
    cooldown = max(state.remaining(LANE), client.trial.data.get("pause_until", 0) - time.time())
    if cooldown:
        beat("degraded", cooldown=cooldown)
        return
    beat("starting")
    try:
        latest = latest_times(client)
    except BatchEnded:
        beat("idle")
        return
    except ET.ParseError as exc:
        raise InvalidMap("Invalid WMS capabilities") from exc
    for layer in LAYERS:
        if layer not in latest or now - latest[layer] > timedelta(hours=3):
            errors[layer] = "missing or stale WMS watermark"
    while time.monotonic() < client.deadline and (task := state.next(LANE)):
        payload = task["payload"]
        layer = payload["layer"]
        ident = task["id"]
        day = date.fromisoformat(payload["day"])
        state.update(ident, status="running")
        beat("acquiring", day=payload["day"], layer=layer)
        archive = None
        try:
            archive = Day(guard, region, layer, day)
            before = summary(archive)
            # A missing capabilities entry must not hide a product outage.
            last = latest.get(layer, now - timedelta(days=1))
            delay = process_day(archive, client, now, last)
        except (InvalidMap, TransientFailure, json.JSONDecodeError) as exc:
            attempts = task["attempts"]
            partial = {}
            if archive is not None:
                result = summary(archive)
                partial["result"] = canonical(result)
                if result != before:
                    attempts = 0
            # An account-wide pause does not imply the current slot is bad.
            if not isinstance(exc, ProviderPause):
                attempts += 1
            errors[layer] = str(exc)
            backoff = max(60 * 2**attempts, getattr(exc, "retry_after", 0))
            state.update(
                ident,
                status="blocked" if attempts >= 5 else "pending",
                attempts=attempts,
                error=str(exc),
                next_attempt=time.time() + backoff,
                **partial,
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

        with file_lock(root / f"locks/{LANE}.lock", blocking=False):
            state = State(root)
            state.recover(LANE)
            try:
                reserve_space(state, guard, LANE, 512 << 20)
                with ExitStack() as stack:
                    client = Batch(state, guard, stack)
                    try:
                        run(state, guard, client, region(config))
                    finally:
                        if client.record:
                            client.trial.data["batches"] += 1
                            client.checkpoint()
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
