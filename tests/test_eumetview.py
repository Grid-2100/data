"""Offline satellite service checks. No provider access or real storage."""

import hashlib
import io
import json
import threading
import time
from contextlib import ExitStack
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from grid2100_data import eumetview as ev
from grid2100_data.eumetview_trial import Trial
from grid2100_data.eumetview_trial import start as start_trial
from grid2100_data.regions import DEFAULT, Region
from grid2100_data.state import State

NO_MATCH = b'<ServiceExceptionReport xmlns="http://www.opengis.net/ogc"><ServiceException>No nearest match found</ServiceException></ServiceExceptionReport>'
FCI = "mtg_fd:rgb_geocolour"
STAMP = "2025-06-21T12:00:00Z"
NOW = datetime.fromisoformat(STAMP)


@pytest.fixture
def guard(tmp_path):
    return SimpleNamespace(root=tmp_path, path=tmp_path.joinpath, check=lambda **kw: None)


@pytest.fixture
def client(guard):
    with ExitStack() as stack:
        yield ev.Batch(guard, guard, stack)


def test_seed_rollover_and_isolation(tmp_path):
    state = State(tmp_path)
    ev.seed(state, DEFAULT, NOW.date())
    first = state.next(ev.LANE)
    assert first["payload"]["day"] == "2025-06-21"
    assert first["payload"]["layer"] == FCI
    state.update(first["id"], status="done")
    n = sum(r["count"] for r in state.counts(ev.LANE))
    ev.seed(state, DEFAULT, NOW.date() + timedelta(days=1))
    assert sum(r["count"] for r in state.counts(ev.LANE)) == n + len(ev.LAYERS)
    assert state.next(ev.LANE)["payload"]["day"] == "2025-06-22"
    assert state.db.execute("SELECT count(*) FROM tasks WHERE status='done'").fetchone()[0] == 1
    with pytest.raises(ValueError):
        ev.seed(state, Region("other", (52, -1, 51, 1)), NOW.date())


def test_capabilities(monkeypatch, client):
    raw = f"""<Layer xmlns="http://www.opengis.net/wms"><Layer><Name>{FCI}</Name>
    <Dimension name="time">2024-09-23T00:00:00Z/{STAMP}/PT10M</Dimension></Layer></Layer>"""
    monkeypatch.setattr(client, "fetch", lambda *_: (raw, {}))
    assert ev.latest_times(client) == {FCI: NOW}


def test_exact_time_required(monkeypatch, client):
    params = dict(LAYERS=FCI, TIME=STAMP)
    headers = {"Content-Type": "image/jpeg"}
    monkeypatch.setattr(client, "fetch", lambda *_: (b"not a JPEG", headers))
    with pytest.raises(ev.InvalidMap):
        ev.request_map(client, params)
    headers["Warning"] = f"99 Nearest value used: time={STAMP} ISO8601 (other)"
    with pytest.raises(ev.InvalidMap):
        ev.request_map(client, params)
    headers["Warning"] = f"99 Nearest value used: time=2025-06-21T12:10:00Z ISO8601 ({FCI})"
    body, meta = ev.request_map(client, params)
    assert body is None and meta["gap"] == "substitution"
    monkeypatch.setattr(
        client,
        "fetch",
        lambda *_: (NO_MATCH, {"Content-Type": "text/xml;charset=UTF-8"}),
    )
    assert ev.request_map(client, params)[1]["gap"] == "no_match"
    monkeypatch.setattr(client, "fetch", lambda *_: (b"server fault", {"Content-Type": "text/xml"}))
    with pytest.raises(ev.InvalidMap):
        ev.request_map(client, params)


def test_jpeg(monkeypatch, client):
    Image = pytest.importorskip("PIL.Image")
    p = dict(ev.map_parameters(DEFAULT.bounds), TIME=STAMP, LAYERS=FCI)
    assert (p["WIDTH"], p["HEIGHT"]) == (900, 1477)
    b = io.BytesIO()
    Image.new("L", (900, 1477)).save(b, format="JPEG")
    data = b.getvalue()
    response = {
        "Content-Type": "image/jpeg",
        "Warning": f"99 Nearest value used: time={STAMP} ISO8601 ({FCI})",
    }
    monkeypatch.setattr(client, "fetch", lambda *_: (data, response))
    body, meta = ev.request_map(client, p)
    assert data == body and meta["quality"] == "low_contrast"
    with pytest.raises(ev.InvalidMap):
        ev.inspect_jpeg(data[:-1000], p)
    with pytest.raises(ev.InvalidMap):
        ev.inspect_jpeg(data, dict(p, WIDTH=500))


@pytest.mark.parametrize("point", ["before_rename", "after_rename"])
def test_crash_recovery(guard, monkeypatch, client, point):
    day = ev.Day(guard, DEFAULT, FCI, NOW.date())
    data = b"bytes"
    entry = dict(
        selected_map_time=STAMP,
        received_at=STAMP,
        quality="decoded",
        bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )

    def stop(*a):
        raise InterruptedError()

    monkeypatch.setattr(ev, "request_map", lambda *_: (data, entry))
    monkeypatch.setattr(day, "finish" if point == "before_rename" else "save", stop)
    with pytest.raises(InterruptedError):
        ev.capture(day, client, [STAMP])
    assert day.pending.exists()
    monkeypatch.setattr(ev, "request_map", lambda *_: pytest.fail("downloaded again"))
    resumed = ev.Day(guard, DEFAULT, FCI, NOW.date())
    ev.capture(resumed, client, [STAMP])
    assert not day.pending.exists()
    assert guard.path(resumed.slots[STAMP]["path"]).read_bytes() == data


def test_reuse_pilot(guard, monkeypatch, client):
    day = ev.Day(guard, DEFAULT, FCI, NOW.date())
    stem = day.base / "pilot-2026-12-22/2025-06-21/1200-mtg_fd-rgb_geocolour"
    path = "raw" / stem.with_suffix(".jpg")
    guard.path(path).parent.mkdir(parents=True)
    guard.path(path).write_bytes(b"pilot")
    receipt = dict(
        url=ev.URL,
        params=dict(day.params, TIME=STAMP),
        warning=f"99 Nearest value used: time={STAMP} ISO8601 ({FCI})",
        selected_map_time=STAMP,
        bytes=5,
        path=str(path),
        sha256=ev.digest_file(guard.path(path)),
        received_at=STAMP,
    )
    ev.atomic_json(guard.path("manifests" / stem.with_suffix(".json")), receipt)
    monkeypatch.setattr(ev, "request_map", lambda *_: pytest.fail("downloaded pilot again"))
    ev.capture(day, client, [STAMP])
    assert json.loads(day.index.read_text())["slots"][STAMP]["path"] == str(path)
    guard.path(path).write_bytes(b"wrong")
    with pytest.raises(ev.InvalidMap):
        day.pilot(STAMP)


def test_latest_then_late_arrival(guard, monkeypatch):
    start = datetime(2025, 1, 10, tzinfo=UTC)
    day = ev.Day(guard, DEFAULT, FCI, start.date())
    calls = []

    def capture(archive, client, stamps):
        for stamp in stamps:
            calls.append(stamp)
            day.slots[stamp] = dict(gap="no_match", checked_at=start.isoformat())

    monkeypatch.setattr(ev, "capture", capture)
    cutoff = start + timedelta(minutes=10)
    assert ev.process_day(day, None, cutoff, cutoff) > 0
    assert calls == ["2025-01-10T00:10:00Z", "2025-01-10T00:00:00Z"]
    ev.process_day(day, None, cutoff, cutoff)
    assert len(calls) == 2
    ev.process_day(day, None, start + timedelta(hours=3), cutoff)
    assert len(calls) == 4


def test_provider_backoff():
    class RateLimit:
        status_code = 429
        headers = {"Retry-After": "650"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    with pytest.raises(ev.TransientFailure) as exc:
        ev.get(SimpleNamespace(get=lambda *a, **kw: RateLimit()), {})
    assert exc.value.retry_after == 650


def test_older_day_with_gaps_closes_and_does_not_redownload(guard, monkeypatch, client):
    from scripts.health import report

    state = State(guard.root / "state")
    day = date(2025, 1, 10)
    state.add(
        ev.LANE, ev.LANE, 0, dict(layer=FCI, day=day.isoformat(), region=DEFAULT.descriptor())
    )
    monkeypatch.setattr(ev, "seed", lambda *_: None)
    monkeypatch.setattr(ev, "latest_times", lambda *_: dict.fromkeys(ev.LAYERS, datetime.now(UTC)))
    calls = []

    def request(client, params):
        calls.append(params["TIME"])
        if params["TIME"].endswith("00:00:00Z"):
            return None, dict(gap="no_match", checked_at=ev.utcnow())
        return b"repeat", dict(
            selected_map_time=params["TIME"],
            received_at=STAMP,
            quality="decoded",
            bytes=6,
            sha256=hashlib.sha256(b"repeat").hexdigest(),
        )

    monkeypatch.setattr(ev, "request_map", request)
    for i in range(3):
        ev.run(state, guard, client, DEFAULT)
        with state.db:
            state.db.execute("UPDATE tasks SET next_attempt=0")
    assert state.next(ev.LANE) is None
    assert len(calls) == len(set(calls)) == 144
    assert len(list(guard.root.rglob("*.jpg"))) == 1
    row = list(report(state.root, datetime.now(UTC)))[0]
    assert row["done"] == 1
    assert row["layers"] == [dict(layer=FCI, images=143, gaps=1, latest="2025-01-10T23:50:00Z")]


def test_isolate_failed_day(guard, monkeypatch, client):
    state = State(guard.root / "state")
    for i, layer in enumerate((FCI, "msg_fes:ir108")):
        state.add(
            ev.LANE, ev.LANE, i, dict(layer=layer, day="2025-01-01", region=DEFAULT.descriptor())
        )
    monkeypatch.setattr(ev, "seed", lambda *_: None)
    monkeypatch.setattr(ev, "latest_times", lambda *_: dict.fromkeys(ev.LAYERS, datetime.now(UTC)))

    def process(day, *args):
        if day.layer == FCI:
            raise ev.InvalidMap("invalid")
        return 0

    monkeypatch.setattr(ev, "process_day", process)
    for _ in range(5):
        ev.run(state, guard, client, DEFAULT)
        with state.db:
            state.db.execute("UPDATE tasks SET next_attempt=0")
    assert {r["status"]: r["count"] for r in state.counts(ev.LANE)} == {"blocked": 1, "done": 1}


def test_trial_expiry_and_restart(guard, monkeypatch):
    with ExitStack() as stack:
        assert ev.Batch(guard, guard, stack).workers == 1
        start_trial(guard.root)
        first = Trial(guard.root)
        assert first.end - first.start == 86400
        assert first.parallel(first.start)
        assert not first.parallel(first.start - 1)
        assert not first.parallel(first.end)
        with pytest.raises(SystemExit):
            start_trial(guard.root)
        batch = ev.Batch(guard, guard, stack)
        assert batch.workers == 2
        assert batch.trial.end == first.end
        batch.next_start = 0
        monkeypatch.setattr(ev.time, "time", lambda: first.end)
        with pytest.raises(ev.BatchEnded):
            batch.begin()
        assert ev.Batch(guard, guard, stack).workers == 1
        assert first.report(first.end + 5000)["elapsed_hours"] == 24


def test_overlap_shared_pacing_and_single_writer(guard, monkeypatch):
    start_trial(guard.root)
    day = ev.Day(guard, DEFAULT, FCI, NOW.date())
    writer = threading.get_ident()
    store = day.store
    entered = threading.Barrier(2, timeout=6)
    starts = []
    stamps = [STAMP, "2025-06-21T11:50:00Z", "2025-06-21T11:40:00Z"]

    def save(*args):
        assert threading.get_ident() == writer
        store(*args)

    def fetch(session, params):
        starts.append((time.monotonic(), session))
        if params["REQUEST"] == "GetCapabilities":
            return b"<Layer/>", {}
        if params["TIME"] in stamps[:2]:
            entered.wait()
        return b"same", {
            "Content-Type": "image/jpeg",
            "Warning": f"99 Nearest value used: time={params['TIME']} ISO8601 ({FCI})",
        }

    monkeypatch.setattr(ev, "get", fetch)
    monkeypatch.setattr(ev, "inspect_jpeg", lambda *_: "decoded")
    monkeypatch.setattr(day, "store", save)
    with ExitStack() as stack:
        batch = ev.Batch(guard, guard, stack)
        batch.next_start = 0
        ev.latest_times(batch)
        ev.capture(day, batch, stamps)
        ev.capture(ev.Day(guard, DEFAULT, FCI, NOW.date()), batch, stamps)
    assert len(starts) == 4
    assert all(b[0] - a[0] >= 0.995 for a, b in zip(starts, starts[1:]))
    assert starts[1][1] is not starts[2][1]
    assert set(day.slots) == set(stamps)
    assert len(list(guard.root.rglob("*.jpg"))) == 1
    stats = Trial(guard.root).data
    assert stats["peak"] == 2 and stats["overlaps"] >= 1
    assert stats["min_spacing_s"] >= 1
    assert stats["http"] == {"200": 4}
    assert stats["images"] == 3 and stats["jpeg_bytes"] == 12


@pytest.mark.parametrize("status", [429, 503, 403])
def test_throttle_while_sibling_waits(guard, monkeypatch, status):
    start_trial(guard.root)
    day = ev.Day(guard, DEFAULT, FCI, NOW.date())
    calls = []

    def throttle(session, params):
        calls.append(params["TIME"])
        raise ev.ProviderPause(SimpleNamespace(status_code=status, headers={"Retry-After": "650"}))

    monkeypatch.setattr(ev, "get", throttle)
    with ExitStack() as stack:
        batch = ev.Batch(guard, guard, stack)
        batch.next_start = 0
        before = time.time()
        with pytest.raises(ev.TransientFailure) as exc:
            ev.capture(day, batch, [STAMP, "2025-06-21T11:50:00Z", "2025-06-21T11:40:00Z"])
        assert exc.value.retry_after == (3600 if status == 403 else 650)
        assert len(calls) == 1
        assert not day.slots
        resumed = ev.Batch(guard, guard, stack)
        assert resumed.workers == 1
        assert resumed.trial.data["pause_until"] >= before + exc.value.retry_after
        assert resumed.trial.data["http"] == {str(status): 1}
        pause = resumed.trial.data["pause_until"]
        if status == 503:
            assert not resumed.trial.parallel(pause + 599)
            assert resumed.trial.parallel(pause + 601)
        else:
            assert resumed.trial.data["fallback_reason"] == f"HTTP {status}"
            assert not resumed.trial.parallel(pause + 601)
        monkeypatch.setattr(ev, "seed", lambda *_: None)
        ev.run(State(guard.root), guard, resumed, DEFAULT)
        assert len(calls) == 1


def test_later_failure_preserves_sibling_gap(guard, monkeypatch):
    start_trial(guard.root)
    day = ev.Day(guard, DEFAULT, FCI, NOW.date())
    ready = threading.Barrier(2)
    stamps = [STAMP, "2025-06-21T11:50:00Z"]

    def fake(session, params):
        ready.wait(5)
        if params["TIME"] == STAMP:
            return NO_MATCH, {"Content-Type": "text/xml"}
        raise ev.ProviderPause(SimpleNamespace(status_code=429, headers={"Retry-After": "900"}))

    monkeypatch.setattr(ev, "get", fake)
    with ExitStack() as stack:
        batch = ev.Batch(guard, guard, stack)
        batch.next_start = 0
        with pytest.raises(ev.TransientFailure, match="HTTP 429"):
            ev.capture(day, batch, stamps)
    recovered = ev.Day(guard, DEFAULT, FCI, NOW.date())
    assert list(recovered.slots) == [STAMP]
    assert recovered.slots[STAMP]["gap"] == "no_match"
    assert Trial(guard.root).data["gaps"] == 1


def test_two_failures_preserve_longest_cooldown(guard, monkeypatch):
    start_trial(guard.root)
    day = ev.Day(guard, DEFAULT, FCI, NOW.date())
    both = threading.Barrier(2, timeout=5)

    def fail(session, params):
        both.wait()
        seconds = "900" if params["TIME"] == STAMP else "60"
        raise ev.ProviderPause(SimpleNamespace(status_code=429, headers={"Retry-After": seconds}))

    monkeypatch.setattr(ev, "get", fail)
    with ExitStack() as stack:
        batch = ev.Batch(guard, guard, stack)
        batch.next_start = 0
        before = time.time()
        with pytest.raises(ev.TransientFailure) as exc:
            ev.capture(day, batch, [STAMP, "2025-06-21T11:50:00Z"])
        assert exc.value.retry_after == 900
        assert not day.slots
        saved = Trial(guard.root).data
        assert saved["http"] == {"429": 2}
        assert saved["pause_until"] >= before + 900


def test_deadline_does_not_close_unfinished_day(guard, client):
    day = ev.Day(guard, DEFAULT, FCI, NOW.date())
    client.next_start = client.deadline = 0
    assert ev.process_day(day, client, NOW + timedelta(days=4), NOW) > 0
    assert day.slots == {}


@pytest.mark.parametrize(
    "response", [NO_MATCH[:-3], b"<html>No nearest match found</html>", b"No nearest match found"]
)
def test_malformed_gap_retried(client, monkeypatch, response):
    monkeypatch.setattr(client, "fetch", lambda *a: (response, {"Content-Type": "text/xml"}))
    with pytest.raises(ev.InvalidMap):
        ev.request_map(client, dict(TIME=STAMP, LAYERS=FCI))


def test_throttle_during_guard_check(guard, monkeypatch):
    start_trial(guard.root)
    checking = threading.Event()
    calls = []

    def check(**kw):
        if calls:
            checking.set()
            assert batch.stop.wait(4)

    def get(session, params):
        calls.append(params)
        assert checking.wait(4)
        raise ev.ProviderPause(SimpleNamespace(status_code=429, headers={"Retry-After": "120"}))

    monkeypatch.setattr(ev, "get", get)
    guard.check = check
    with ExitStack() as stack:
        batch = ev.Batch(guard, guard, stack)
        batch.next_start = 0
        responses = [batch.pool.submit(batch.fetch, {}) for _ in range(2)]
        assert {type(f.exception(timeout=7)) for f in responses} == {
            ev.BatchEnded,
            ev.ProviderPause,
        }
        assert len(calls) == 1 and batch.failure.retry_after == 120


@pytest.mark.parametrize(
    "change",
    [
        {"selected_map_time": "2025-06-21T11:50:00Z"},
        {"received_at": "2025-06-21"},
        {"path": "raw/another.jpg"},
        {"repeated": True},
        {"bytes": 0},
        {"sha256": "bad"},
        {"gap": "no_match", "checked_at": "bad"},
    ],
)
@pytest.mark.parametrize("pending", [False, True])
def test_bad_receipt_isolated(guard, change, pending):
    day = ev.Day(guard, DEFAULT, FCI, NOW.date())
    entry = dict(
        path=str(day.image_path(STAMP)),
        received_at=STAMP,
        selected_map_time=STAMP,
        quality="decoded",
        bytes=1,
        sha256="0" * 64,
    )
    entry.update(change)
    if pending:
        ev.atomic_json(day.pending, dict(stamp=STAMP, entry=entry))
    else:
        ev.atomic_json(day.index, dict(day.header, slots={STAMP: entry}))
    with pytest.raises(ev.InvalidMap):
        ev.Day(guard, DEFAULT, FCI, NOW.date())


@pytest.mark.parametrize("stamp,checked", [("2025-06-21T12:05:00Z", STAMP), (STAMP, "broken")])
def test_bad_gap_isolated(guard, stamp, checked):
    day = ev.Day(guard, DEFAULT, FCI, NOW.date())
    ev.atomic_json(
        day.index, dict(day.header, slots={stamp: dict(gap="no_match", checked_at=checked)})
    )
    with pytest.raises(ev.InvalidMap):
        ev.Day(guard, DEFAULT, FCI, NOW.date())


def test_provider_pauses_preserve_day(guard, client, monkeypatch):
    state = State(guard.root / "state")
    state.add(ev.LANE, ev.LANE, 0, dict(layer=FCI, day=STAMP[:10], region=DEFAULT.descriptor()))
    monkeypatch.setattr(ev, "seed", lambda *_: None)
    monkeypatch.setattr(ev, "latest_times", lambda *_: dict.fromkeys(ev.LAYERS, datetime.now(UTC)))

    def process(day, *a):
        stamp = f"2025-06-21T{len(day.slots):02}:00:00Z"
        day.store(
            stamp,
            day.image_path(stamp),
            b"1",
            dict(
                bytes=1,
                sha256=hashlib.sha256(b"1").hexdigest(),
                received_at=STAMP,
                selected_map_time=stamp,
                quality="decoded",
            ),
        )
        raise ev.ProviderPause(SimpleNamespace(status_code=503, headers={}))

    monkeypatch.setattr(ev, "process_day", process)
    for i in range(6):
        with pytest.raises(ev.ProviderPause):
            ev.run(state, guard, client, DEFAULT)
        state.db.execute("UPDATE tasks SET next_attempt=0")
        row = state.next(ev.LANE)
        assert row["attempts"] == 0 and json.loads(row["result"])["images"] == i + 1
