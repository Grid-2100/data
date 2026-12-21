import os

import icechunk
import numpy as np
import pytest
import zarr

from grid2100_data import cams, precision, upgrade, weather
from grid2100_data.http import PermanentFailure
from grid2100_data.reader import CamsReader, Era5Reader


class Guard:
    def __init__(self, path):
        self.fd = os.open(path, os.O_DIRECTORY)
        self.path = path.joinpath

    def check(self):
        pass


def test_cams_packing():
    values = (np.arange(254, dtype="f8") * 1.2).astype("f4")
    codes = precision.pack_cams(np.append(values, np.float32(np.nan)))
    assert codes.tolist() == list(range(254)) + [255]
    np.testing.assert_array_equal(precision.unpack_cams(codes)[:-1], values)
    with pytest.raises(PermanentFailure):
        precision.pack_cams(np.array([1.0], dtype="f4"))
    with pytest.raises(PermanentFailure):
        precision.unpack_cams(np.array([254], dtype="u1"))


@pytest.fixture
def legacy_cams(tmp_path):
    path = tmp_path / "store"
    repo = icechunk.Repository.create(icechunk.local_filesystem_storage(str(path)))
    s = repo.writable_session("main")
    g = zarr.group(s.store)
    fields = list(cams.FIELDS)
    g.attrs.update(dict(variables=fields, version=cams.VERSION, grid2100_layout_version=1))
    coverage = np.array([1, 1, 0, 0, 1], dtype="u1")
    g.create_array(
        "time", data=np.arange(1, 6, dtype="i8") * 900, attributes={"interval_end": True}
    )
    for axis in ("latitude", "longitude"):
        g.create_array(axis, data=np.array([0.0]))
    g.create_group("_coverage").create_array("present", data=coverage)
    g.create_group("_ingest").create_group("task").attrs["manifest"] = "original"
    codes = np.array([0, 27, 255, 255, 253], dtype="u1")[:, None, None]
    values = precision.unpack_cams(codes)
    for name in fields:
        g.create_array(
            name,
            data=values,
            chunks=(2, 2, 2),
            fill_value=np.nan,
            dimension_names=("time", "latitude", "longitude"),
            attributes=dict(
                units="Wh m-2", source_variable=cams.FIELDS[name], interval_duration_seconds=900
            ),
        )
    before = s.commit("old")
    guard = Guard(tmp_path)
    yield path, repo, before, guard
    os.close(guard.fd)


def test_migration(legacy_cams, monkeypatch):
    path, repo, before, guard = legacy_cams
    fields = list(cams.FIELDS)
    coverage = np.array([1, 1, 0, 0, 1], dtype="u1")
    codes = np.array([0, 27, 255, 255, 253], dtype="u1")[:, None, None]
    values = precision.unpack_cams(codes)
    original = upgrade._convert
    seen = []

    def interrupt(source, target, name, kind):
        seen.append(name)
        if len(seen) == 2:
            raise RuntimeError("stop")
        return original(source, target, name, kind)

    monkeypatch.setattr(upgrade, "_convert", interrupt)
    with pytest.raises(RuntimeError, match="stop"):
        upgrade.migrate(repo, guard, "cams")
    assert repo.lookup_branch("main") == before
    with pytest.raises(ValueError, match="incomplete"):
        CamsReader(path, snapshot_id=repo.lookup_branch(f"precision-v2-{before}"))
    after = upgrade.migrate(repo, guard, "cams")
    assert seen.count(fields[0]) == 1
    assert after != before and upgrade.migrate(repo, guard, "cams") == after
    for snap, expected in [(before, values), (after, codes)]:
        reader = CamsReader(path, snapshot_id=snap)
        group = reader.group
        result = reader.read_window(fields[0], "1970-01-01", "1970-01-01T00:30")
        np.testing.assert_array_equal(result["values"], values[:2])
        np.testing.assert_array_equal(group["_coverage/present"][:], coverage)
        assert group["_ingest/task"].attrs["manifest"] == "original"
        for name in fields:
            np.testing.assert_array_equal(group[name][:], expected)


def test_precision():
    assert set(precision.ERA_PRECISION) == set(weather.SL_ALIASES + weather.PL_ALIASES)
    data = np.array([273.03125, 273.09375, np.nan, -0.0, 0.001, 1e8], dtype="f4")
    errors = {}
    out = precision.round_era("t2m", data, errors)
    np.testing.assert_array_equal(out[:3], [273, 273.125, np.nan])
    assert out[-1] == data[-1]
    assert errors["t2m"]["max_abs_error"] == 0.03125
    assert errors["t2m"]["retained_at_full_precision"] == 1
    assert np.signbit(out[3])
    with pytest.raises(PermanentFailure):
        precision.round_era("u", np.array([np.inf], dtype="f4"), {})
    for key, policy in precision.ERA_PRECISION.items():
        rounded = precision.round_era(key, data, {})
        assert np.nanmax(abs(rounded - data)) <= policy["max_abs_error"]
        np.testing.assert_array_equal(rounded, precision.round_era(key, rounded, {}))


def test_arco_ingest_and_replay_across_chunk_boundary(tmp_path, monkeypatch):
    guard = Guard(tmp_path)
    monkeypatch.setattr(weather, "verify_manifest", lambda *_: "digest")
    config = {"era5": {"start": "2024-01-01", "allocated_end_exclusive": "2024-01-09"}}
    x = np.full((3, 19, 23), 273.03125, dtype="f4")
    x[1, 0, 0] = np.nan
    task = dict(id="test", kind="arco", payload={"variable": "sst"})
    args = (
        task,
        x,
        weather.epoch("2024-01-07T23:00"),
        slice(32, 51),
        slice(32, 55),
        guard,
        config,
        "test.json",
    )
    snapshot = weather.ingest_arco(*args)
    assert weather.ingest_arco(*args) == snapshot
    reader = Era5Reader(tmp_path / "standardised/era5/gb_large/single-levels.icechunk")
    g = reader.group
    expected = np.full_like(x, 273)
    expected[1, 0, 0] = np.nan
    np.testing.assert_array_equal(g["sst"][167:170, 32:, 32:], expected)
    assert g["_ingest/test"].attrs["precision_errors"]["sst"]["max_abs_error"] == 0.03125
    assert np.isnan(g["sst"][166]).all() and np.isnan(g["sst"][170]).all()
    assert x[0, 0, 0] == 273.03125
    os.close(guard.fd)


@pytest.mark.parametrize("kind", ["single", "pressure"])
def test_era_migration_keeps_axes_and_masks(tmp_path, kind):
    config = {"era5": {"start": "2024-01-01", "allocated_end_exclusive": "2024-01-02"}}
    path = tmp_path / kind
    repo = weather.repository(path)
    s = repo.writable_session("main")
    g = zarr.group(s.store)
    weather.ensure_weather(g, kind, config)
    g.attrs["grid2100_layout_version"] = 1
    for name in g.attrs["variables"]:
        del g[name].attrs["precision"]
    name = g.attrs["variables"][0]
    x = np.full((2, 51, 55), 273.094, dtype="f4")
    x[0, 3, 4] = np.nan
    level = () if kind == "single" else (0,)
    selection = (slice(0, 2),) + level
    g[name][selection] = x
    g["_coverage/present"][(0,) + level + (slice(0, 2),)] = 1
    g["_provenance/expver"][(0,) + level + (slice(0, 2),)] = 5
    original = s.commit("legacy")
    guard = Guard(tmp_path)
    with pytest.raises(PermanentFailure, match="layout"):
        weather.ensure_weather(Era5Reader(path).group, kind, config)
    new = upgrade.migrate(repo, guard, kind)
    assert new != original and upgrade.migrate(repo, guard, kind) == new
    v1 = Era5Reader(path, snapshot_id=original)
    v2 = Era5Reader(path)
    weather.ensure_weather(v2.group, kind, config)
    for key in ["time", "latitude", "longitude", "_coverage/present", "_provenance/expver"]:
        np.testing.assert_array_equal(v1.group[key][:], v2.group[key][:])
    np.testing.assert_array_equal(v1.group[name][selection], x)
    np.testing.assert_array_equal(v2.group[name][selection], precision.round_era(name, x, {}))
    assert v2.group.attrs["precision_upgrade"]["source_snapshot"] == original
    assert v2.group.attrs["precision_upgrade"]["fields"][name]["max_abs_error"] > 0
    assert np.isnan(v2.group[name][2:]).all()
    os.close(guard.fd)


def test_retry_must_sync_existing_commit(tmp_path, monkeypatch):
    import ctypes
    import errno
    from types import SimpleNamespace

    guard = Guard(tmp_path)
    config = {"era5": {"start": "2024-01-01", "allocated_end_exclusive": "2024-01-02"}}
    monkeypatch.setattr(weather, "verify_manifest", lambda *_: "digest")
    args = (
        dict(id="test", kind="arco", payload=dict(variable="t2m")),
        np.zeros((1, 32, 32), "f4"),
        weather.epoch("2024-01-01"),
        slice(0, 32),
        slice(0, 32),
        guard,
        config,
        "test.json",
    )

    def fail(fd):
        assert fd == guard.fd
        ctypes.set_errno(errno.EIO)
        return -1

    with monkeypatch.context() as m:
        m.setattr(ctypes, "CDLL", lambda *a, **kw: SimpleNamespace(syncfs=fail))
        with pytest.raises(OSError) as first:
            weather.ingest_arco(*args)
        with pytest.raises(OSError) as replay:
            weather.ingest_arco(*args)
        assert first.value.errno == replay.value.errno == errno.EIO
    repo = weather.repository(tmp_path / "standardised/era5/gb_large/single-levels.icechunk")
    committed = repo.lookup_branch("main")
    assert weather.ingest_arco(*args) == committed
    os.close(guard.fd)


@pytest.mark.parametrize("key", ["scale_factor", "add_offset"])
def test_upgrade_rejects_unexpected_cf_scaling(tmp_path, key):
    config = {"era5": {"start": "2024-01-01", "allocated_end_exclusive": "2024-01-02"}}
    repo = weather.repository(tmp_path / "era")
    s = repo.writable_session("main")
    group = zarr.group(s.store)
    weather.ensure_weather(group, "single", config)
    group.attrs["grid2100_layout_version"] = 1
    group["t2m"].attrs[key] = 0.1
    original = s.commit("unexpected scaling")
    guard = Guard(tmp_path)
    with pytest.raises(PermanentFailure):
        upgrade.migrate(repo, guard, "single")
    assert repo.lookup_branch("main") == original
    os.close(guard.fd)


def test_documented_precision_and_statistics_across_blocks():
    # Independent expectations. The policy under test cannot supply its own limits.
    for names, bits, limit in [
        ("t2m d2m skt stl1 stl2 stl3 stl4 sst t", 12, 0.03125),
        ("sp msl", 12, 8),
        ("u10 v10 u100 v100 fg10 u v", 12, 0.02),
        ("tcc lcc mcc hcc swvl1 swvl2 swvl3 swvl4", 12, 0.0001),
        ("blh", 13, 0.5),
        ("tp sf sd", 23, 0),
        ("sshf slhf ssrd fdir ssrdc cdir", 14, 128),
        ("r", 13, 0.01),
        ("z", 15, 1),
        ("w", 14, 0.001),
    ]:
        for name in names.split():
            p = precision.ERA_PRECISION[name]
            assert (p["fraction_bits"], p["max_abs_error"]) == (bits, limit)
    errors = {}
    for value in (273.03125, 273.0):
        precision.round_era("t2m", np.array([value, 1e8], dtype="f4"), errors)
    assert errors["t2m"] == dict(max_abs_error=0.03125, retained_at_full_precision=2)
    rain = np.array([1.234567e-7, 0.00012345], dtype="f4")
    for name in ("tp", "sd", "sf"):
        np.testing.assert_array_equal(precision.round_era(name, rain, {}), rain)


def test_pressure_ingest_reads_correct_level_and_provenance(tmp_path, monkeypatch):
    guard = Guard(tmp_path)
    start = "2024-01-01"
    end = "2024-01-01T01:00"
    config = dict(
        era5=dict(start=start, allocated_end_exclusive=end),
        region="tiny",
        regions={"tiny": [50.25, 0, 50, 0.25]},
    )
    task = dict(
        id="fixture", kind="cds", payload=dict(product="pressure", variables=["t"], start=start)
    )
    data = np.empty((1, 8, 1, 2, 2), dtype="f4")
    data[0] = np.arange(8)[:, None, None, None] + 273.03125
    refs = np.full((1, 8, 1), weather.epoch(start), dtype="i8")
    monkeypatch.setattr(weather, "verify_manifest", lambda *_: "source")
    monkeypatch.setattr(
        weather,
        "decode_grib",
        lambda *_: (data, dict(expver=np.ones_like(refs), forecast_reference_time=refs)),
    )
    weather.ingest_grib(task, None, guard, config, "manifest")
    reader = Era5Reader(tmp_path / "standardised/era5/tiny/pressure-levels.icechunk")
    for level, index in [(850, 5), (500, 7)]:
        window = reader.read_window("t", start, end, pressure_level=level)
        assert window["pressure_level"] == level
        np.testing.assert_array_equal(window["values"], np.full((1, 2, 2), 273 + index))
        assert reader.group["_provenance/expver"][0, index, 0] == 1
        assert reader.group["_provenance/forecast_reference_time"][0, index, 0] == weather.epoch(
            start
        )
    assert (
        reader.group["_ingest/fixture"].attrs["precision_errors"]["t"]["max_abs_error"] == 0.03125
    )
    with pytest.raises(ValueError, match="memory"):
        reader.read_window("t", start, end, max_bytes=8 * 2 * 2 * 4 - 1)
    os.close(guard.fd)


def test_arco_partial_tile_and_midnight_interval(tmp_path, monkeypatch):
    guard = Guard(tmp_path)
    start = "2024-01-01"
    config = dict(
        era5=dict(start=start, allocated_end_exclusive="2024-01-02"),
        region="tiny",
        regions={"tiny": [50.25, 0, 50, 0.25]},
    )
    monkeypatch.setattr(weather, "verify_manifest", lambda *_: "source")
    task = dict(id="fixture", kind="arco", payload=dict(variable="ssrd"))

    def ingest(rows):
        return weather.ingest_arco(
            task,
            np.ones((1, rows, 2), "f4"),
            weather.epoch(start),
            slice(0, rows),
            slice(0, 2),
            guard,
            config,
            "manifest",
        )

    with pytest.raises(PermanentFailure, match="tile"):
        ingest(1)
    ingest(2)
    reader = Era5Reader(tmp_path / "standardised/era5/tiny/single-levels.icechunk")
    window = reader.read_window("ssrd", start, "2024-01-01T01:00")
    assert window["interval_start"].tolist() == [weather.epoch("2023-12-31T23:00")]
    assert window["interval_end"].tolist() == [weather.epoch(start)]
    os.close(guard.fd)


def test_reject_changed_precision_and_incorrect_readback():
    group = zarr.group()
    weather.ensure_weather(
        group, "single", {"era5": {"start": "2024-01-01", "allocated_end_exclusive": "2024-01-02"}}
    )
    group["t2m"].attrs["precision"] = dict(fraction_bits=11)
    with pytest.raises(PermanentFailure, match="variable"):
        weather.check_unwritten(group, "t2m", "single", (0, slice(0, 1), 0, 0))
    array = np.zeros(3, dtype="f4")
    array.flags.writeable = False

    class LostWrite:
        def __setitem__(self, index, data):
            pass

        def __getitem__(self, index):
            return array[index]

    with pytest.raises(PermanentFailure, match="read-back"):
        weather.write_era(LostWrite(), slice(None), "t2m", np.ones(3, dtype="f4"), {})


def test_upgrade_rejects_wrong_checkpoint_parent(legacy_cams):
    _, repo, base, guard = legacy_cams
    branch = f"precision-v2-{base}"
    repo.create_branch(branch, base)
    s = repo.writable_session(branch)
    g = zarr.open_group(s.store, mode="r+")
    g.attrs["precision_upgrade"] = dict(source_snapshot="wrong", fields={})
    s.commit("unrelated checkpoint")
    with pytest.raises(PermanentFailure):
        upgrade.migrate(repo, guard, "cams")
    assert repo.lookup_branch("main") == base


@pytest.mark.parametrize("fault", ["write", "missing", "race", "sync"])
def test_upgrade_failure_before_and_after_promotion(legacy_cams, monkeypatch, fault):
    _, repo, base, guard = legacy_cams
    if fault == "write":
        write = zarr.Array.__setitem__

        def lost_write(self, key, value):
            if self.path != "ghi_all_sky":
                write(self, key, value)

        monkeypatch.setattr(zarr.Array, "__setitem__", lost_write)
        with pytest.raises(PermanentFailure, match="read-back"):
            upgrade.migrate(repo, guard, "cams")
    elif fault == "missing":
        coordinates = icechunk.Session.chunk_coordinates

        async def drop_chunks(self, path):
            if self.snapshot_id == base:
                async for c in coordinates(self, path):
                    yield c

        monkeypatch.setattr(icechunk.Session, "chunk_coordinates", drop_chunks)
        with pytest.raises(PermanentFailure):
            upgrade.migrate(repo, guard, "cams")
    elif fault == "race":
        reset = icechunk.Repository.reset_branch

        def advance(self, *args, **kwargs):
            writer = self.writable_session("main")
            zarr.open_group(writer.store, mode="r+").attrs["changed"] = True
            writer.commit("independent advance")
            return reset(self, *args, **kwargs)

        monkeypatch.setattr(icechunk.Repository, "reset_branch", advance)
        with pytest.raises(icechunk.ConflictError):
            upgrade.migrate(repo, guard, "cams")
        assert CamsReader(legacy_cams[0]).group.attrs["changed"]
        return
    else:
        sync = upgrade.sync_archive

        def fail_after_publish(g):
            if repo.lookup_branch("main") != base:
                raise OSError("failed after promotion")
            sync(g)

        with monkeypatch.context() as m:
            m.setattr(upgrade, "sync_archive", fail_after_publish)
            for _ in range(2):
                with pytest.raises(OSError, match="after promotion"):
                    upgrade.migrate(repo, guard, "cams")
        ready = repo.lookup_branch("main")
        assert ready != base and upgrade.migrate(repo, guard, "cams") == ready
        return
    assert repo.lookup_branch("main") == base
