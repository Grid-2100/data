"""No provider credentials. Exercise the whole NetCDF -> Icechunk path on a tiny grid."""

import os
import zipfile

import netCDF4
import numpy as np
import pytest
import zarr

from grid2100 import cams, providers
from grid2100.http import PermanentFailure
from grid2100.state import State, task_id


class Guard:
    def __init__(self, path):
        self.root = path
        self.fd = os.open(path, os.O_DIRECTORY)

    def check(self):
        pass

    def path(self, name):
        return self.root / name


def test_coverage_and_recovery(tmp_path):
    state = State(tmp_path)
    cams.seed_cams(state)
    cams.seed_cams(state)
    assert state.counts("cams")[0]["count"] == 252
    assert (
        sum(len(cams.interval_ends(y, m)) for y in range(2005, 2026) for m in range(1, 13))
        == 736320
    )
    entry = state.next("cams")
    assert entry["payload"] == cams.selection(2025, 6)
    state.update(entry["id"], status="running", submitting_at="now")
    with pytest.raises(providers.Deferred):
        providers.check_outstanding(state, {"id": "another"})
    with pytest.raises(ValueError):
        state.retry(entry["id"], True)
    state.update(entry["id"], remote_job="saved")
    state.recover("cams")
    assert state.next("cams")["remote_job"] == "saved"


def test_reconcile_order():
    original = cams.selection(2025, 6)
    assert providers.normalized_request(original) == providers.normalized_request(
        dict(original, area=[61.5, -9.0, 49.5, 2.5])
    )
    assert providers.normalized_request(original) != providers.normalized_request(
        dict(original, area=original["area"][::-1])
    )


@pytest.fixture
def tiny(tmp_path, monkeypatch):
    monkeypatch.setattr(cams, "LAT", np.array([50.05, 50.15]))
    monkeypatch.setattr(cams, "LON", np.array([-1.95, -1.85]))
    monkeypatch.setattr(cams, "FIRST", 2024)
    monkeypatch.setattr(cams, "STOP", 2025)
    monkeypatch.setattr(cams, "CHUNKS", (192, 2, 2))
    guard = Guard(tmp_path)
    yield guard
    os.close(guard.fd)


def fixture_month(guard, month, err=None):
    times = cams.interval_ends(2024, month)
    path = guard.path(f"{month}.zip")
    with zipfile.ZipFile(path, "w") as zf:
        for code, (alias, _) in cams.COMPONENTS.items():
            for condition, sky in cams.SKIES.items():
                key = f"{alias}_{sky}"
                file = guard.path(f"v4.6_rev2_{code}_{condition}_2024_{month:02d}.nc")
                with netCDF4.Dataset(file, "w") as nc:
                    for axis, values, units in [
                        ("latitude", cams.LAT[::-1], "degrees_north"),
                        ("longitude", cams.LON, "degrees_east"),
                        ("time", times, "seconds since 1970-01-01 00:00:00"),
                    ]:
                        nc.createDimension(axis, len(values))
                        a = nc.createVariable(axis, "f8", (axis,))
                        a.units = units
                        a[:] = values
                    a.calendar = "gregorian"
                    a.timezone = "UTC"
                    if err == "shift":
                        a[1] = times[1] + 0.5
                    var = cams.FIELDS[key]
                    if err == "swap" and alias == "ghi":
                        var = cams.FIELDS["ghi_clear_sky"]
                    v = nc.createVariable(
                        var, "u1", ("time", "latitude", "longitude"), fill_value=255
                    )
                    v.units = "W h m-2"
                    v.valid_range = np.array([0, 253], dtype="u1")
                    val = 3 if alias == "ghi" else 2 if alias == "bhi" else 1
                    v[:] = val
                    v[:, 0, 1] = 255
                    v[1, 1, 0] = 254
                    if err == "nan" and alias == "dni":
                        v[:] = 255
                    if err == "closure" and alias == "ghi":
                        v[0, 0, 0] = 100
                    v.scale_factor = 1.2
                zf.write(file, file.name)
    payload = cams.selection(2024, month)
    task = dict(id=task_id("ads", payload), kind="ads", payload=payload)
    return path, guard, task, "manifest.json", {"sha256": "sample"}, lambda x: None


def test_leap_month_commit_replay_and_boundary(tiny):
    args = fixture_month(tiny, 2)
    snapshot, validation = cams.ingest_month(*args)
    assert validation["interval_count"] == 29 * 96
    assert validation["last_interval_end_epoch"] == cams.month_start(2024, 3)
    assert validation["fields"]["ghi_all_sky"]["pixels_missing_entire_month"] == 1
    assert validation["fields"]["ghi_all_sky"]["intermittent_missing_values"] == 1
    assert cams.ingest_month(*args) == (snapshot, validation)
    cams.ingest_month(*fixture_month(tiny, 1))
    assert cams.ingest_month(*args)[0] == snapshot
    reader = cams.repository(tiny.path(cams.STORE)).readonly_session("main")
    group = zarr.open_group(reader.store, mode="r", use_consolidated=False)
    assert group["_coverage/present"][:].sum() == 60 * 96
    assert np.isnan(group["ghi_all_sky"][31 * 96, 1, 1])
    assert group["ghi_all_sky"][31 * 96, 0, 0] == pytest.approx(3.6)
    assert group["time"][60 * 96 - 1] == cams.month_start(2024, 3)
    from grid2100.reader import CamsReader, IncompleteCoverage

    pinned = CamsReader(tiny.path(cams.STORE), snapshot_id=snapshot)
    window = pinned.read_window("ghi_all_sky", "2024-02-29", "2024-03-01")
    assert len(window["values"]) == 96
    assert window["interval_start"][0] == cams.month_start(2024, 3) - 86400
    assert window["interval_end"][-1] == cams.month_start(2024, 3)
    with pytest.raises(IncompleteCoverage):
        pinned.read_window("ghi_all_sky", "2024-01-31", "2024-02-02")
    with pytest.raises(ValueError, match="memory"):
        pinned.read_window("ghi_all_sky", "2024-02-29", "2024-03-01", max_bytes=1)


@pytest.mark.parametrize("err", ["shift", "swap", "nan", "closure"])
def test_invalid_month_never_commits(tiny, err):
    args = fixture_month(tiny, 2, err)
    repo = cams.repository(tiny.path(cams.STORE))
    before = repo.lookup_branch("main")
    with pytest.raises(PermanentFailure):
        cams.ingest_month(*args)
    assert repo.lookup_branch("main") == before


def test_definitive_rejection_vs_ambiguous_post(tmp_path, monkeypatch):
    import requests

    from grid2100.http import TransientFailure

    state = State(tmp_path)
    req = cams.selection(2005, 1)
    state.add("cams", "ads", 0, req)
    entry = state.next("cams")
    monkeypatch.setattr(providers, "account_idle", lambda config: None)

    class Client:
        def get_process(self, dataset):
            return self

        def submit(self, payload):
            response = requests.Response()
            response.status_code = 429
            response.headers["Retry-After"] = "370"
            response.request = requests.Request("POST", "https://example.invalid").prepare()
            raise requests.HTTPError(response=response)

    with pytest.raises(TransientFailure) as failure:
        providers.resume_or_submit(Client(), entry, state, req, cams.DATASET, {})
    assert failure.value.retry_after == 370
    assert state.next("cams")["submitting_at"] is None

    class Interruption(Client):
        def submit(self, payload):
            raise requests.Timeout

    with pytest.raises(requests.Timeout):
        providers.resume_or_submit(Interruption(), entry, state, req, cams.DATASET, {})
    assert state.next("cams")["submitting_at"] is not None


def test_recover_saved_ads_request_after_restart(tmp_path, monkeypatch):
    from types import SimpleNamespace

    state = State(tmp_path)
    req = cams.selection(2024, 2)
    entry = state.add("cams", "ads", 0, req)
    state.update(entry, remote_job="saved", status="running")
    state.recover("cams")
    remote = SimpleNamespace(
        request_id="saved",
        status="successful",
        get_results=lambda: SimpleNamespace(location="unused", content_length=123),
    )
    client = SimpleNamespace(get_remote=lambda ident: remote if ident == "saved" else None)
    monkeypatch.setattr(providers, "copernicus_client", lambda endpoint, cred: client)
    monkeypatch.setattr(providers, "download", lambda url, path, **kw: kw["expected_size"])
    guard = Guard(tmp_path)
    result = providers.retrieve(
        state.next("cams"),
        state,
        guard,
        {"credentials": {"cds_file": "unused"}},
        lambda x: None,
        cams.DATASET,
        req,
        tmp_path / "a.zip",
        512 * 1024**2,
    )
    os.close(guard.fd)
    assert result == (123, "saved")


def test_rate_limit_survives_restart_across_both_weather_workers(tmp_path):
    from grid2100.http import TransientFailure

    state = State(tmp_path)
    guard = Guard(tmp_path)
    try:
        with pytest.raises(TransientFailure):
            with providers.provider_slot(state, "copernicus", guard):
                raise TransientFailure("HTTP 429", 370)
        recovered = State(tmp_path)
        assert recovered.remaining("copernicus") > 360
        with pytest.raises(providers.Deferred):
            with providers.provider_slot(recovered, "copernicus", guard):
                pytest.fail("second worker must respect Retry-After")
        with providers.provider_slot(recovered, "hf", guard):
            assert recovered.remaining("hf") == 0
    finally:
        os.close(guard.fd)
