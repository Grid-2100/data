import errno
import json

import numpy as np
import pytest

from grid2100_data import worker
from grid2100_data.http import MissingObject, PermanentFailure, TaskFailure
from grid2100_data.providers import intersections
from grid2100_data.regions import DEFAULT, region
from grid2100_data.sst import require_masked
from grid2100_data.state import State
from grid2100_data.storage import ArchiveSyncError, StorageUnavailable


def test_crops():
    assert DEFAULT.area("era5") == DEFAULT.area("cams") == [61.5, -10, 49, 3.5]
    assert list(map(len, DEFAULT.axes("era5"))) == [51, 55]
    assert list(map(len, DEFAULT.axes("cams"))) == [125, 135]
    fr = region(dict(region="fr_large", regions={"fr_large": [51.13, -5.09, 41.1, 9.41]}))
    assert fr.area("era5") == [51, -5, 41.25, 9.25]
    assert fr.area("cams") == [51.1, -5.1, 41.1, 9.4]
    with pytest.raises(ValueError):
        region(dict(region="../bad", regions={"../bad": [50, 1, 40, 3]}))


def test_offset_tiles():
    for origin in range(8):
        data = np.arange(90)
        for start, stop in [(0, 32), (32, 55), (0, 1)]:
            result = np.full(stop - start, -1)
            for block, src, dst in intersections(origin, start, stop):
                result[dst] = data[block * 4 : block * 4 + 4][src]
            np.testing.assert_array_equal(result, data[origin + start : origin + stop])


def test_sparse_sst_requires_entire_source_chunk_masked():
    mask = np.ones((12, 12), bool)
    mask[7, 7] = False
    require_masked(mask, 0, 1)
    with pytest.raises(TaskFailure):
        require_masked(mask, 1, 1)
    with pytest.raises(TaskFailure):
        require_masked(mask, 10, 10)


@pytest.mark.parametrize(
    "error,expected",
    [
        (MissingObject, "quarantined"),
        (PermanentFailure, "blocked"),
        (StorageUnavailable, "pending"),
        (lambda msg: ArchiveSyncError(errno.EIO, msg), "blocked"),
        (lambda msg: ArchiveSyncError(errno.ENOSPC, msg), "pending"),
    ],
)
def test_isolation(tmp_path, monkeypatch, error, expected):
    config = dict(state_root=tmp_path, acquisition=dict(max_transient_attempts=6))
    state = State(tmp_path)
    first = state.add("era5", "arco", 0, dict(region=DEFAULT.descriptor(), n=1))
    second = state.add("era5", "arco", 1, dict(region=DEFAULT.descriptor(), n=2))

    def work(task, *args):
        if task["id"] == first:
            raise error("test")
        return {"bytes": 1}

    monkeypatch.setattr(worker, "acquire_arco", work)
    monkeypatch.setattr(worker, "reserve_space", lambda *args: 0)
    monkeypatch.setattr(worker.logging, "disable", lambda *_: None)
    worker.run(config, type("Guard", (), {"check": lambda self: None})(), "era5")
    result = dict(state.db.execute("select id,status from tasks"))
    assert result[first] == expected
    assert result[second] == ("done" if expected == "quarantined" else "pending")
    if expected == "blocked":
        worker.run(config, type("Guard", (), {"check": lambda self: None})(), "era5")
        assert dict(state.db.execute("select id,status from tasks")) == result
    if expected == "quarantined":
        assert json.loads((tmp_path / "health-era5.json").read_text())["phase"] == "incomplete"
        state.retry(first)
        assert state.next("era5")["id"] == first


def test_incomplete_inputs_prevent_commit(tmp_path):
    state = State(tmp_path)
    src = state.add("cams", "ads_tile", 1, dict(tile=1))
    dst = state.add("cams", "ads", 0, dict(tile=2))
    state.db.execute("INSERT INTO inputs VALUES (?,?)", (dst, src))
    state.update(src, status="quarantined")
    assert state.next("cams") is None
    state.update(src, status="done", result="{}")
    assert state.next("cams")["id"] == dst
    assert state.inputs(dst)[0]["id"] == src


def test_time_append_cannot_change_old_timestamps():
    import numcodecs

    from grid2100_data.providers import verify_time_prefix

    codec = numcodecs.Blosc()
    spec = dict(shape=[7], chunks=[4], dtype="<i8", compressor=codec.get_config())
    original = codec.encode(np.array([4, 5, 6, 0], dtype="<i8"))
    verify_time_prefix(spec, 1, original, codec.encode(np.array([4, 5, 6, 7], dtype="<i8")))
    with pytest.raises(PermanentFailure):
        verify_time_prefix(spec, 1, original, codec.encode(np.array([4, 5, 7, 8], dtype="<i8")))


@pytest.mark.parametrize("cached", [True, False])
def test_arco_cache_and_live_validation(tmp_path, monkeypatch, cached):
    from types import SimpleNamespace

    import numcodecs

    from grid2100_data import providers as mod

    md = json.loads(mod.ARCO_METADATA.read_text())["metadata"]
    called = []
    origin = mod.epoch("1940-01-01T00:00:00Z")

    def download(url, target, **kw):
        field, key = target.parts[-2:]
        spec = md[field + "/.zarray"]
        shape = spec["chunks"]
        if field == "latitude":
            data = np.arange(shape[0]) * 0.25 - 90
        elif field == "longitude":
            data = np.arange(shape[0]) * 0.25 - 180
        elif field == "time":
            data = origin + 3600 * (np.arange(shape[0]) + int(key) * shape[0])
        else:
            assert bool(url) == (not cached)
            assert cached or called == ["connect", "verify"]
            data = np.full(shape, 280)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(
            numcodecs.get_codec(spec["compressor"]).encode(data.astype(spec["dtype"]))
        )
        return {"bytes": target.stat().st_size}

    def connect():
        called.append("connect")
        return object(), {}

    monkeypatch.setattr(mod, "local_complete", lambda path: cached or path.parent.name != "t2m")
    monkeypatch.setattr(mod, "download", download)
    monkeypatch.setattr(mod, "verify_arco", lambda *args: called.append("verify"))
    task = dict(
        payload=dict(
            variable="t2m", latitude_indices=[0, 4], longitude_indices=[0, 8], time_chunk=7
        )
    )
    config = dict(
        era5=dict(start="2001-01-01T00:00:00Z", arco_end_exclusive="2001-01-01T01:00:00Z")
    )
    guard = SimpleNamespace(root=tmp_path, path=tmp_path.joinpath)
    values, *_ = mod.fetch_arco(task, guard, config, lambda _: None, connect)
    assert called == ([] if cached else ["connect", "verify"])
    assert values.shape == (1, 4, 8) and (values == 280).all()


def test_same_region_drives_all_requests(tmp_path):
    import tomllib

    from grid2100_data import RESOURCES
    from grid2100_data.cams import seed_cams
    from grid2100_data.providers import cds_request
    from grid2100_data.seed import seed

    config = tomllib.loads((RESOURCES / "config/production.example.toml").read_text())
    config.update(region="fr_large", regions={"fr_large": [52, -6, 41, 10]})
    state = State(tmp_path)
    seed(state, config)
    seed_cams(state, config)
    expected = region(config).descriptor()
    tasks = state.db.execute("select kind,payload from tasks where lane!='pv'")
    stops = set()
    for kind, body in tasks:
        p = json.loads(body)
        assert p["region"] == expected
        if kind == "arco":
            if p["time_chunk"] == 11 and p["variable"] == "t2m":
                stops.add((p["latitude_indices"][1], p["longitude_indices"][1]))
        elif kind == "ads":
            assert p["area"] == [52, -6, 41, 10]
        elif p["start"] in ("2016-01-01T00:00:00Z", "2001-01-01T00:00:00Z"):
            assert cds_request(p)["area"] == [52, -6, 41, 10]
    assert stops == {(y, x) for y in [32, 45] for x in [32, 64, 65]}


def test_layout_uses_exact_edge_tiles_and_checks_saved_widths():
    import zarr

    from grid2100_data import weather
    from grid2100_data.regions import era5_tiles

    assert era5_tiles(55) == [[0, 32], [32, 55]]
    assert era5_tiles(64) == [[0, 32], [32, 64]]
    config = {"era5": {"start": "2024-01-01", "allocated_end_exclusive": "2024-01-02"}}
    group = zarr.group()
    weather.ensure_weather(group, "single", config)
    mask = group["_coverage/present"]
    assert mask.shape[1:] == (24, 2, 2)
    assert group["t2m"].chunks == (168, 32, 32)
    for axis in ("latitude_tile_width", "longitude_tile_width"):
        group["_coverage"].attrs[axis] = 30
        with pytest.raises(PermanentFailure, match="layout"):
            weather.ensure_weather(group, "single", config)
        group["_coverage"].attrs[axis] = 32
    mask.resize((*mask.shape[:-1], 3))
    with pytest.raises(PermanentFailure, match="layout"):
        weather.ensure_weather(group, "single", config)
