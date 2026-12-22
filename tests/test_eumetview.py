"""Offline satellite service checks. No provider access or real storage."""

import hashlib
import io
import json
import time
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from grid2100_data import eumetview as ev
from grid2100_data.regions import DEFAULT, Region
from grid2100_data.state import State

FCI = "mtg_fd:rgb_geocolour"
STAMP = "2025-06-21T12:00:00Z"
NOW = datetime.fromisoformat(STAMP)


@pytest.fixture
def guard(tmp_path):
    return SimpleNamespace(root=tmp_path, path=tmp_path.joinpath, check=lambda **kw: None)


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


def test_capabilities(monkeypatch):
    raw = f"""<Layer xmlns="http://www.opengis.net/wms"><Layer><Name>{FCI}</Name>
    <Dimension name="time">2024-09-23T00:00:00Z/{STAMP}/PT10M</Dimension></Layer></Layer>"""
    monkeypatch.setattr(ev, "get", lambda *_: (raw, {}))
    assert ev.latest_times(None, None) == {FCI: NOW}


def test_exact_time_required(monkeypatch):
    params = dict(LAYERS=FCI, TIME=STAMP)
    headers = {"Content-Type": "image/jpeg"}
    monkeypatch.setattr(ev, "get", lambda *_: (b"not a JPEG", headers))
    with pytest.raises(ev.InvalidMap):
        ev.request_map(None, None, params)
    headers["Warning"] = f"99 Nearest value used: time={STAMP} ISO8601 (other)"
    with pytest.raises(ev.InvalidMap):
        ev.request_map(None, None, params)
    headers["Warning"] = f"99 Nearest value used: time=2025-06-21T12:10:00Z ISO8601 ({FCI})"
    body, meta = ev.request_map(None, None, params)
    assert body is None and meta["gap"] == "substitution"
    monkeypatch.setattr(
        ev,
        "get",
        lambda *_: (b"No nearest match found", {"Content-Type": "text/xml;charset=UTF-8"}),
    )
    assert ev.request_map(None, None, params)[1]["gap"] == "no_match"
    monkeypatch.setattr(ev, "get", lambda *_: (b"server fault", {"Content-Type": "text/xml"}))
    with pytest.raises(ev.InvalidMap):
        ev.request_map(None, None, params)


def test_jpeg(monkeypatch):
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
    monkeypatch.setattr(ev, "get", lambda *_: (data, response))
    body, meta = ev.request_map(None, None, p)
    assert data == body and meta["quality"] == "low_contrast"
    with pytest.raises(ev.InvalidMap):
        ev.inspect_jpeg(data[:-1000], p)
    with pytest.raises(ev.InvalidMap):
        ev.inspect_jpeg(data, dict(p, WIDTH=500))


@pytest.mark.parametrize("point", ["before_rename", "after_rename"])
def test_crash_recovery(guard, monkeypatch, point):
    day = ev.Day(guard, DEFAULT, FCI, NOW.date())
    data = b"bytes"
    entry = dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())

    def stop(*a):
        raise InterruptedError()

    monkeypatch.setattr(ev, "request_map", lambda *_: (data, entry))
    monkeypatch.setattr(day, "finish" if point == "before_rename" else "save", stop)
    with pytest.raises(InterruptedError):
        day.capture(None, STAMP)
    assert day.pending.exists()
    monkeypatch.setattr(ev, "request_map", lambda *_: pytest.fail("downloaded again"))
    resumed = ev.Day(guard, DEFAULT, FCI, NOW.date())
    resumed.capture(None, STAMP)
    assert not day.pending.exists()
    assert guard.path(resumed.slots[STAMP]["path"]).read_bytes() == data


def test_reuse_pilot(guard, monkeypatch):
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
    day.capture(None, STAMP)
    assert json.loads(day.index.read_text())["slots"][STAMP]["path"] == str(path)
    guard.path(path).write_bytes(b"wrong")
    with pytest.raises(ev.InvalidMap):
        day.pilot(STAMP)


def test_latest_then_late_arrival(guard, monkeypatch):
    start = datetime(2025, 1, 10, tzinfo=UTC)
    day = ev.Day(guard, DEFAULT, FCI, start.date())
    calls = []

    def capture(client, stamp):
        calls.append(stamp)
        day.slots[stamp] = dict(gap="no_match", checked_at=start.isoformat())

    monkeypatch.setattr(day, "capture", capture)
    cutoff = start + timedelta(minutes=10)
    assert ev.process_day(day, None, cutoff, cutoff, time.monotonic() + 10) > 0
    assert calls == ["2025-01-10T00:10:00Z", "2025-01-10T00:00:00Z"]
    ev.process_day(day, None, cutoff, cutoff, time.monotonic() + 10)
    assert len(calls) == 2
    ev.process_day(day, None, start + timedelta(hours=3), cutoff, time.monotonic() + 10)
    assert len(calls) == 4


def test_provider_backoff(guard):
    class RateLimit:
        status_code = 429
        headers = {"Retry-After": "650"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    with pytest.raises(ev.TransientFailure) as exc:
        ev.get(SimpleNamespace(get=lambda *a, **kw: RateLimit()), guard, {})
    assert exc.value.retry_after == 650


def test_older_day_with_gaps_closes_and_does_not_redownload(guard, monkeypatch):
    from scripts.health import report

    state = State(guard.root / "state")
    day = date(2025, 1, 10)
    state.add(
        ev.LANE, ev.LANE, 0, dict(layer=FCI, day=day.isoformat(), region=DEFAULT.descriptor())
    )
    monkeypatch.setattr(ev, "seed", lambda *_: None)
    monkeypatch.setattr(ev, "latest_times", lambda *_: dict.fromkeys(ev.LAYERS, datetime.now(UTC)))
    calls = []

    def request(client, guard, params):
        calls.append(params["TIME"])
        if params["TIME"].endswith("00:00:00Z"):
            return None, dict(gap="no_match", checked_at=ev.utcnow())
        return b"repeat", dict(bytes=6, sha256=hashlib.sha256(b"repeat").hexdigest())

    monkeypatch.setattr(ev, "request_map", request)
    for i in range(3):
        ev.run(state, guard, None, DEFAULT)
        with state.db:
            state.db.execute("UPDATE tasks SET next_attempt=0")
    assert state.next(ev.LANE) is None
    assert len(calls) == len(set(calls)) == 144
    assert len(list(guard.root.rglob("*.jpg"))) == 1
    row = list(report(state.root, datetime.now(UTC)))[0]
    assert row["done"] == 1
    assert row["layers"] == [dict(layer=FCI, images=143, gaps=1, latest="2025-01-10T23:50:00Z")]


def test_isolate_failed_day(guard, monkeypatch):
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
        ev.run(state, guard, None, DEFAULT)
        with state.db:
            state.db.execute("UPDATE tasks SET next_attempt=0")
    assert {r["status"]: r["count"] for r in state.counts(ev.LANE)} == {"blocked": 1, "done": 1}
