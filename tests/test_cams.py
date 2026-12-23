"""No provider credentials. Exercise the whole NetCDF -> Icechunk path on a tiny grid."""

import os
import zipfile

import netCDF4
import numpy as np
import pytest
import zarr

from grid2100_data import cams, precision, providers
from grid2100_data.http import PermanentFailure
from grid2100_data.regions import DEFAULT, Region
from grid2100_data.state import State, task_id

CROP = Region("test", (50.2, -2, 50, -1.8))
LAT, LON = CROP.axes("cams")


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
    assert entry["payload"] == dict(cams.selection(2025, 6), region=DEFAULT.descriptor())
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
        dict(original, area=[61.5, -10, 49.0, 3.5])
    )
    assert providers.normalized_request(original) != providers.normalized_request(
        dict(original, area=original["area"][::-1])
    )


@pytest.fixture
def tiny(tmp_path, monkeypatch):
    monkeypatch.setattr(cams, "FIRST", 2024)
    monkeypatch.setattr(cams, "STOP", 2025)
    monkeypatch.setattr(cams, "CHUNKS", (192, 2, 2))
    guard = Guard(tmp_path)
    yield guard
    os.close(guard.fd)


def fixture_month(guard, month, err=None, *, crop=CROP):
    lat, lon = crop.axes("cams")
    times = cams.interval_ends(2024, month)
    path = guard.path(f"{crop.name}-{month}.zip")
    with zipfile.ZipFile(path, "w") as zf:
        for code, (alias, _) in cams.COMPONENTS.items():
            for condition, sky in cams.SKIES.items():
                key = f"{alias}_{sky}"
                file = guard.path(f"v4.6_rev2_{code}_{condition}_2024_{month:02d}.nc")
                with netCDF4.Dataset(file, "w") as nc:
                    for axis, values, units in [
                        ("latitude", lat[::-1], "degrees_north"),
                        ("longitude", lon, "degrees_east"),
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
                    v.scale_factor = 2.4 if err == "scale" else 1.2
                zf.write(file, file.name)
    payload = cams.selection(2024, month, crop)
    task = dict(id=task_id("ads", payload), kind="ads", payload=payload)
    return (
        path,
        guard,
        task,
        "manifest.json",
        {"sha256": "sample"},
        lambda x: None,
        crop,
    )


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
    reader = cams.repository(tiny.path(cams.store(CROP))).readonly_session("main")
    group = zarr.open_group(reader.store, mode="r", use_consolidated=False)
    assert group["_coverage/present"][:].sum() == 60 * 96
    assert group["ghi_all_sky"][31 * 96, 1, 1] == 255
    assert group["ghi_all_sky"][31 * 96 + 1, 0, 0] == 255
    precision.check_cams_array(group["ghi_all_sky"])
    assert group["ghi_all_sky"][31 * 96, 0, 0] == 3
    assert group["time"][60 * 96 - 1] == cams.month_start(2024, 3)
    from grid2100_data.reader import CamsReader, IncompleteCoverage

    pinned = CamsReader(tiny.path(cams.store(CROP)), snapshot_id=snapshot)
    window = pinned.read_window("ghi_all_sky", "2024-02-29", "2024-03-01")
    assert len(window["values"]) == 96
    assert window["values"].dtype == np.float32
    assert window["values"][0, 0, 0] == pytest.approx(3.6)
    assert np.isnan(window["values"][0, 1, 1])
    assert window["interval_start"][0] == cams.month_start(2024, 3) - 86400
    assert window["interval_end"][-1] == cams.month_start(2024, 3)
    with pytest.raises(IncompleteCoverage):
        pinned.read_window("ghi_all_sky", "2024-01-31", "2024-02-02")
    with pytest.raises(ValueError, match="memory"):
        pinned.read_window(
            "ghi_all_sky", "2024-02-29", "2024-03-01", max_bytes=96 * len(LAT) * len(LON) * 4 - 1
        )


@pytest.mark.parametrize("err", ["shift", "swap", "nan", "closure"])
def test_invalid_month_never_commits(tiny, err):
    args = fixture_month(tiny, 2, err)
    repo = cams.repository(tiny.path(cams.store(CROP)))
    before = repo.lookup_branch("main")
    with pytest.raises(PermanentFailure):
        cams.ingest_month(*args)
    assert repo.lookup_branch("main") == before


def test_definitive_rejection_vs_ambiguous_post(tmp_path, monkeypatch):
    import requests

    from grid2100_data.http import TransientFailure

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
    from grid2100_data.http import TransientFailure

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


def test_new_user_downloads_full_region(tmp_path):
    state = State(tmp_path)
    cams.seed_cams(state)
    first = state.next("cams")
    assert first["payload"]["area"] == [61.5, -10, 49, 3.5]
    assert state.inputs(first["id"]) == []
    assert first["kind"] == "ads"


def saved_month(guard, state, month):
    from grid2100_data.http import digest_file
    from grid2100_data.storage import atomic_json

    request = cams.selection(2024, month, CROP)
    key = state.add("cams", "ads", month, dict(request, region=CROP.descriptor()))
    path = guard.path(f"raw/cams/solar-radiation/4.6_rev2/test/2024/{month:02d}.zip")
    path.parent.mkdir(parents=True, exist_ok=True)
    fixture_month(guard, month)[0].rename(path)
    receipt = dict(
        sha256=digest_file(path),
        bytes=path.stat().st_size,
        source_id=f"ads:{key}",
        complete=True,
        received_at="2026-01-01T00:00:00Z",
        request_id="saved",
    )
    atomic_json(path.with_name(path.name + ".receipt.json"), receipt)
    return path, receipt


def test_full_month_acquisition_and_replay(tiny, monkeypatch):
    import json

    config = {"region": CROP.name, "regions": {CROP.name: CROP.bounds}}
    state = State(tiny.root)
    path, receipt = saved_month(tiny, state, 2)
    args = state.next("cams"), state, tiny, config, lambda *_: None
    monkeypatch.setattr(
        providers, "copernicus_client", lambda *_: pytest.fail("Unexpected network access")
    )
    result = cams.acquire_cams(*args)
    record = json.loads(tiny.path(result["manifest"]).read_text())
    assert record["version"] == "4.6_rev2"
    assert record["provenance"]["licence"]["redistribution"] == "permitted_with_conditions"
    assert record["request"] == cams.selection(2024, 2, CROP)
    assert record["receipt"] == receipt
    assert record["request_id"] == "saved"
    assert record["source_path"] == str(path.relative_to(tiny.root))
    assert (
        record["validation"]["fields"]["ghi_all_sky"]["source_variable"]
        == cams.FIELDS["ghi_all_sky"]
    )
    assert cams.acquire_cams(*args) == result
    tiny.path(result["manifest"]).unlink()
    assert cams.acquire_cams(*args) == result
    path.write_bytes(b"changed")
    with pytest.raises(PermanentFailure, match="checksum"):
        cams.acquire_cams(*args)


def test_incomplete_area_rejected_before_request(tiny, monkeypatch):
    config = {"region": CROP.name, "regions": {CROP.name: CROP.bounds}}
    payload = dict(cams.selection(2024, 1, CROP), area=[50.1, -2, 50, -1.8])
    monkeypatch.setattr(cams, "retrieve", lambda *_: pytest.fail("Unexpected network access"))
    with pytest.raises(PermanentFailure, match="selection"):
        cams.acquire_cams(dict(kind="ads", payload=payload), None, tiny, config, None)


def test_cams_crash_before_manifest_then_upgrade(tiny, monkeypatch):
    import json

    from grid2100_data import upgrade, weather

    cfg = dict(region=CROP.name, regions={CROP.name: CROP.bounds})
    state = State(tiny.root)
    payload = dict(cams.selection(2024, 2, CROP), region=CROP.descriptor())
    tid = state.add("cams", "ads", 0, payload)
    task = state.next("cams")
    repo = cams.repository(tiny.path(cams.store(CROP)))
    session = repo.writable_session("main")
    g = zarr.group(session.store)
    g.attrs.update(
        dict(variables=list(cams.FIELDS), version=cams.VERSION, grid2100_layout_version=1)
    )
    g.create_group("_coverage").create_array("present", data=np.ones(1, dtype="u1"))
    g.create_group("_ingest")
    for name, field in cams.FIELDS.items():
        g.create_array(
            name,
            data=np.zeros((1, 2, 2), "f4"),
            fill_value=np.nan,
            attributes=dict(units="Wh m-2", source_variable=field),
        )
    manifest = f"manifests/cams/{CROP.name}/{tid}.json"
    validation = {"readback": "legacy"}
    old = weather.finish_commit(
        session, g, task, tiny, manifest, dict(source_sha256="source", validation=validation)
    )
    assert upgrade.migrate(repo, tiny, "cams") != old
    monkeypatch.setattr(
        cams, "retrieve", lambda *a, **kw: (dict(sha256="source", bytes=1), "saved")
    )
    args = task, state, tiny, cfg, lambda *_: None
    assert cams.acquire_cams(*args)["icechunk_snapshot"] == old
    path = tiny.path(manifest)
    record = json.loads(path.read_text())
    assert record["layout_version"] == 1 and record["validation"] == validation
    assert cams.acquire_cams(*args)["icechunk_snapshot"] == old
    for key, value in [
        ("layout_version", 999),
        ("validation", {}),
        ("icechunk_path", "elsewhere"),
        ("icechunk_snapshot", None),
    ]:
        path.write_text(json.dumps(dict(record, **{key: value})))
        with pytest.raises(PermanentFailure):
            cams.acquire_cams(*args)


def test_cams_replay_rejects_changed_source_and_overwrite(tiny):
    path, guard, task, manifest, receipt, heartbeat, crop = fixture_month(tiny, 2)
    snapshot, _ = cams.ingest_month(path, guard, task, manifest, receipt, heartbeat, crop)
    with pytest.raises(PermanentFailure, match="source has changed"):
        cams.ingest_month(path, guard, task, manifest, {"sha256": "changed"}, heartbeat, crop)
    with pytest.raises(PermanentFailure, match="already ingested"):
        cams.ingest_month(path, guard, dict(task, id="other"), manifest, receipt, heartbeat, crop)
    assert cams.repository(tiny.path(cams.store(crop))).lookup_branch("main") == snapshot


def test_cams_layout_rejects_clock_and_encoding_changes(tiny):
    g = zarr.group()
    cams.layout(g, CROP)
    for key, value in [("scale_factor", 0.1), ("add_offset", 1)]:
        a = g["ghi_all_sky"]
        a.attrs[key] = value
        with pytest.raises(PermanentFailure, match="encoding"):
            cams.layout(g, CROP)
        del a.attrs[key]
        a.attrs.update(precision.CAMS_ATTRS)
    g["time"][1] = 0
    with pytest.raises(PermanentFailure, match="coordinates"):
        cams.layout(g, CROP)


def test_bad_source_scale_rejected_before_decoding(tiny):
    with pytest.raises(PermanentFailure, match="packing"):
        cams.ingest_month(*fixture_month(tiny, 2, err="scale"))


def test_cams_lost_write_cannot_commit(tiny, monkeypatch):
    args = fixture_month(tiny, 2)
    repo = cams.repository(tiny.path(cams.store(CROP)))
    before = repo.lookup_branch("main")
    original = zarr.Array.__setitem__

    def drop_field(self, key, value):
        if self.path != "ghi_all_sky":
            original(self, key, value)

    monkeypatch.setattr(zarr.Array, "__setitem__", drop_field)
    with pytest.raises(PermanentFailure, match="read-back"):
        cams.ingest_month(*args)
    assert repo.lookup_branch("main") == before


def test_verify_cams_requires_every_month_and_matches_source_codes(tiny, monkeypatch):
    import json

    from grid2100_data.verify_cams import verify

    config = {"region": CROP.name, "regions": {CROP.name: CROP.bounds}}
    state = State(tiny.root)
    monkeypatch.setattr(
        providers, "copernicus_client", lambda *_: pytest.fail("Expected offline replay")
    )
    for month in range(1, 13):
        path, _ = saved_month(tiny, state, month)
        task = state.next("cams")
        result = cams.acquire_cams(task, state, tiny, config, lambda *_: None)
        state.update(task["id"], status="done", result=json.dumps(result))
        if month == 11:
            with pytest.raises(PermanentFailure, match="Incomplete"):
                verify(tiny, CROP)
    summary = verify(tiny, CROP)
    assert summary["months"] == 12 and summary["intervals"] == 366 * 96
    assert summary["snapshot"] == result["icechunk_snapshot"]
    with path.open("r+b") as stream:
        original = stream.read(1)
        stream.seek(0)
        stream.write(b"X")
        stream.flush()
        with pytest.raises(PermanentFailure, match="checksum"):
            verify(tiny, CROP)
        stream.seek(0)
        stream.write(original)
    session = cams.repository(tiny.path(cams.store(CROP))).writable_session("main")
    g = zarr.open_group(session.store, mode="r+")
    g["ghi_all_sky"][0, 0, 0] = 0
    session.commit("simulated later corruption")
    with pytest.raises(PermanentFailure, match="data mismatch"):
        verify(tiny, CROP)


@pytest.mark.parametrize("problem", ["bad", "crc", "schema"])
def test_cams_zip_failure_classification(tmp_path, problem):
    from grid2100_data.http import ObjectTransferFailure

    path = tmp_path / "new.zip.part"
    if problem == "bad":
        path.write_bytes(b"garbage")
    else:
        with zipfile.ZipFile(path, "w") as z:
            for k in cams.FIELDS:
                z.writestr(k, b"payload")
                if problem == "schema":
                    break
        if problem == "crc":
            path.write_bytes(path.read_bytes().replace(b"payload", b"damaged", 1))
    with pytest.raises(PermanentFailure if problem == "schema" else ObjectTransferFailure):
        cams.check_zip(path)
