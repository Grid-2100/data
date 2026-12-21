"""Regression tests for the ERA5 GRIB sentinel and immutable store axes."""

import hashlib
from types import SimpleNamespace

import numpy as np
import pytest
import zarr

from grid2100_data import storage, weather
from grid2100_data.http import PermanentFailure
from scripts import repair_era5_bitmap as repair


@pytest.mark.parametrize("bitmap", [None, [1, 0, 1]])
def test_bitmap_distinguishes_real_9999_from_missing(monkeypatch, bitmap):
    info = {"bitmapPresent": int(bitmap is not None), "numberOfMissing": int(bitmap is not None)}
    monkeypatch.setattr(weather.ec, "codes_get", lambda _, key: info[key])
    monkeypatch.setattr(weather.ec, "codes_get_array", lambda *_: np.array(bitmap))
    monkeypatch.setattr(
        weather.ec, "codes_get_values", lambda _: np.array([9999.0, 9999.0, 8000.0])
    )
    expected = [[9999, np.nan if bitmap else 9999, 8000]]
    np.testing.assert_array_equal(weather.grib_values(1, 1, 3), expected)


def config():
    return {
        "region": "historic",
        "regions": {"historic": [63, -16, 47, 6]},
        "era5": {"start": repair.START, "allocated_end_exclusive": "2016-01-01T03:00:00Z"},
    }


def test_shifted_clock_and_covered_hours_are_rejected():
    group = zarr.group()
    weather.ensure_weather(group, "single", config())
    shifted = {
        "era5": {"start": "2016-01-02T00:00:00Z", "allocated_end_exclusive": "2016-01-02T03:00:00Z"}
    }
    with pytest.raises(PermanentFailure, match="axes"):
        weather.ensure_weather(group, "single", shifted)
    with pytest.raises(PermanentFailure, match="outside"):
        weather.check_window(group, weather.epoch(repair.START) - 3600, 1)
    group["_coverage/present"][0, 1, 0, 0] = 1
    with pytest.raises(PermanentFailure, match="overwrite"):
        weather.check_unwritten(group, "t2m", "single", (0, slice(0, 3), 0, 0))


def test_bitmap_repair_is_exact_and_recovers_after_commit(tmp_path, monkeypatch):
    """Use a synthetic three-hour store, never the production archive."""
    guard = SimpleNamespace(root=tmp_path, path=tmp_path.joinpath, check=lambda: None)
    repo = weather.repository(guard.path(repair.STORE))
    session = repo.writable_session("main")
    group = zarr.open_group(session.store, mode="a")
    weather.ensure_weather(group, "pressure", config())
    group["_ingest"].create_group(repair.ORIGINAL)
    group["_coverage/present"][:] = 1
    values = np.full((6, 8, 3, 65, 89), np.nan, dtype="f4")
    values[4, 4, :, 0, 0] = 9999
    values[4, 4, 2, 0, 1] = 13
    group["z"][2, 4, 0, 1] = 13
    parent = session.commit("Original")
    monkeypatch.setattr(repair, "PARENT", parent)
    monkeypatch.setattr(
        repair, "EXPECTED", {(f"2016-01-01T0{h}:00:00Z", 47, -16) for h in range(3)}
    )
    raw = guard.path(f"raw/ecmwf/era5/pressure/2016/01/{repair.ORIGINAL}.grib")
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"fixture")
    monkeypatch.setattr(repair, "SOURCE_SHA", hashlib.sha256(raw.read_bytes()).hexdigest())
    monkeypatch.setattr(weather, "decode_grib", lambda *_: (values, None))
    monkeypatch.setattr(
        storage.ctypes, "CDLL", lambda *_a, **_kw: SimpleNamespace(syncfs=lambda _: 0)
    )
    guard.fd = None
    values[0, 0, 0, 0, 0] = 283
    with pytest.raises(ValueError, match="Unexpected differences"):
        repair.repair(guard, config(), True)
    assert repo.lookup_branch("main") == parent
    values[0, 0, 0, 0, 0] = np.nan
    result = repair.repair(guard, config(), True)
    assert len(result["changes"]) == 3
    old = zarr.open_group(repo.readonly_session(snapshot_id=parent).store, mode="r")
    assert np.isnan(old["z"][0, 4, 0, 0])
    guard.path(repair.MANIFEST).unlink()
    assert repair.repair(guard, config(), True) == result
    assert repair.repair(guard, config(), True) == result
    assert repo.lookup_branch("main") == result["icechunk_snapshot"]
