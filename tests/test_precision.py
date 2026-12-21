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


def test_migration(tmp_path, monkeypatch):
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
    os.close(guard.fd)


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
