import hashlib
import json
import zipfile
from datetime import UTC, date, datetime
from io import BytesIO

import polars as pl
import pytest

from grid2100_data.power import history, live
from grid2100_data.power.common import EXTRA, pv_frame
from grid2100_data.power.settlement import GP9_COLUMNS, demand, gp9, settlement_times
from grid2100_data.state import State


class Guard:
    def __init__(self, root):
        self.root = root

    def check(self):
        pass

    def path(self, relative):
        return self.root / relative


def test_settlement_days():
    df = pl.DataFrame(
        dict(
            settlement_date=[date(2023, 3, 26), date(2023, 10, 29), date(2023, 10, 29)],
            settlement_period=[46, 1, 50],
        )
    )
    out = settlement_times(df)
    assert out["interval_start"].dt.strftime("%F %R").to_list() == [
        "2023-03-26 22:30",
        "2023-10-28 23:00",
        "2023-10-29 23:30",
    ]
    with pytest.raises(ValueError):
        settlement_times(df.with_columns(settlement_period=47))


@pytest.mark.parametrize("label", ["01-Jan-23", "01-JAN-2023", "2023-01-01", "01/01/2023"])
def test_neso_dates(label):
    csv = f"SETTLEMENT_DATE,SETTLEMENT_PERIOD,ND,TSD\n{label},1,34567,\n"
    data = demand(BytesIO(csv.encode()), 2023)
    assert data["interval_start"][0] == datetime(2023, 1, 1, tzinfo=UTC)
    assert data["tsd"][0] is None


def receipt(at=0):
    return dict(received_at=f"2026-12-22T12:{at:02d}:00Z", sha256=str(at))


def test_gp9_month_checkpoint(tmp_path):
    path = tmp_path / "gp9.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "GP9_202009.csv",
            ",".join(GP9_COLUMNS)
            + "\nC0301002,20200901,_A,20180505,DF,19,20190621,AMEM_1,1,F,12.738,I\n",
        )
    first = gp9(Guard(tmp_path), path, receipt(), "flows")
    assert first["rows"] == 1
    target = tmp_path / "standardised/flows/202009.parquet"
    result = pl.read_parquet(target)
    assert result["interval_start"][0] == datetime(2018, 5, 4, 23, tzinfo=UTC)
    assert result["flow_run_date"][0] == date(2020, 9, 1)
    assert result["import_export_indicator"][0] == "I"
    assert gp9(Guard(tmp_path), path, receipt(), "flows") == first
    target.write_bytes(b"broken")
    with pytest.raises(ValueError):
        gp9(Guard(tmp_path), path, receipt(), "flows")


def test_pv_intervals():
    doc = dict(
        meta=["gsp_id", "datetime_gmt", "generation_mw", *EXTRA.split(",")],
        data=[
            [
                0,
                "2026-12-22T12:00:00Z",
                1.0,
                100.0,
                200.0,
                9,
                "2026-12-22T12:04:00Z",
                None,
                None,
                None,
                None,
                None,
            ]
        ],
    )
    df = pv_frame(doc, "gsp", 0)
    assert df["interval_start"][0].minute == 30
    assert df["provider_updated_at"][0].minute == 4
    assert df["provider_published_at"][0] is None
    with pytest.raises(ValueError):
        pv_frame(doc, "gsp", 1)


def test_live_revisions_and_replay(tmp_path, monkeypatch):
    guard = Guard(tmp_path)
    now = datetime(2026, 12, 22, 12, tzinfo=UTC)
    row = dict(
        dataset="NDF",
        publishTime="2026-12-22T11:30:00Z",
        startTime="2026-12-23T00:00:00Z",
        settlementDate="2026-12-23",
        settlementPeriod=1,
        boundary="N",
        demand=121,
    )
    for minute, value in enumerate([121, 121, 122]):
        row["demand"] = value
        body = json.dumps({"data": [row]}).encode()
        rec = receipt(minute)
        rec.update(sha256=hashlib.sha256(body).hexdigest())
        monkeypatch.setattr(live, "fetch", lambda *args: (body, rec))
        latest = live.collect(None, guard, None, "NDF", now, {})
        assert latest["added"] == int(minute != 1)
    df = pl.read_parquet(tmp_path / "standardised/electricity/live/ndf/2026/12/22.parquet")
    assert df["received_at"].dt.minute().to_list() == [0, 2]
    assert df["demand"].to_list() == [121, 122]
    assert df["forecast_issue_time"].null_count() == 2
    assert len(list(tmp_path.rglob("*.json.gz"))) == 3


def test_feed_failure_does_not_stop_other_feeds(tmp_path, monkeypatch):
    state = State(tmp_path)

    def collect(client, guard, state, feed, now, previous):
        if feed == "pvlive":
            raise ValueError("invalid sample")
        return {"rows": 1}

    monkeypatch.setattr(live, "collect", collect)
    with pytest.raises(SystemExit):
        live.run(Guard(tmp_path), state)
    result = json.loads((tmp_path / "health-power-live.json").read_text())
    assert list(result["errors"]) == ["pvlive"]
    assert result["feeds"]["TSDF"]["rows"] == 1


def test_history_queue_and_recovery(tmp_path):
    state = State(tmp_path)
    spec = dict(cutoff="2016-12-31T23:30:00Z", name="gsp")
    doc = dict(meta=["gsp_id"], data=[[0], [1]])
    for _ in range(2):
        assert history.expand(state, spec, doc)["tasks"] == 7
    assert sum(r["count"] for r in state.counts(history.LANE)) == 7
    task = state.next(history.LANE)
    state.update(task["id"], status="running")
    state.recover(history.LANE)
    assert state.next(history.LANE)["id"] == task["id"]
    assert task["payload"]["end"] == "2013-12-31T23:30:00Z"


def test_distinct_capacity_editions_with_shared_filename():
    filename = "20240903T201550_capacity_by_20220314_GSP.csv.gz"

    def asset(edition):
        return history.archive_path(
            dict(
                path="pvlive/capacity/" + filename,
                url=f"https://storage.googleapis.com/sheffieldsolarcapacity/{edition}/{filename}",
                cutoff="2026-12-22T12:00:00Z",
            )
        )

    assert asset("20240903") != asset("20241210")


def test_live_interrupted_conversion(tmp_path, monkeypatch):
    row = dict(
        dataset="INDO",
        publishTime="2026-12-22T11:30:00Z",
        startTime="2026-12-22T11:00:00Z",
        settlementDate="2026-12-22",
        settlementPeriod=23,
        demand=100,
    )
    body = json.dumps({"data": [row]}).encode()
    rec = receipt()
    rec.update(sha256=hashlib.sha256(body).hexdigest())
    guard = Guard(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(live, "fetch", lambda *args: (body, rec))

        def interrupt(*args):
            raise InterruptedError

        patch.setattr(live, "parquet", interrupt)
        with pytest.raises(InterruptedError):
            live.collect(None, guard, None, "INDO", datetime(2026, 12, 22, 12, tzinfo=UTC), {})
    pending = tmp_path / "manifests/electricity/live/indo/pending.json"
    saved = json.loads(pending.read_text())
    restored = live.finish(guard, pending, saved)
    assert restored["added"] == 1 and not pending.exists()
    assert restored["received_at"] == rec["received_at"]


@pytest.mark.parametrize("damage", ["header", "truncated", "disk"])
def test_bad_pending_does_not_stall_feed(tmp_path, monkeypatch, damage):
    guard = Guard(tmp_path)
    state = State(tmp_path)
    monkeypatch.setattr(live, "FEEDS", ("INDO",))
    pending = guard.path("manifests/electricity/live/indo/pending.json")
    raw = guard.path("original.gz")
    data = live.gzip.compress(b"{}")
    raw.write_bytes(b"bad" if damage == "header" else data[:-2])
    at = "2026-12-22T05:00:00Z"
    live.atomic_json(
        pending,
        dict(
            feed="INDO",
            window_start=at,
            window_end=at,
            received_at=at,
            raw=raw.name,
            sha256="wrong",
        ),
    )
    calls = []
    monkeypatch.setattr(live, "collect", lambda *a: calls.append(1) or {})
    if damage == "disk":
        monkeypatch.setattr(
            type(raw), "read_bytes", lambda p: (_ for _ in ()).throw(OSError("EIO"))
        )
    with pytest.raises(SystemExit):
        live.run(guard, state)
    if damage == "disk":
        assert pending.exists() and not calls
        return
    assert not pending.exists() and raw.exists()
    assert json.loads(next(pending.parent.rglob("*.json")).read_text())["validation"] == "failed"
    live.run(guard, state)
    assert len(calls) == 2


@pytest.mark.parametrize("feed", ["FREQ", "rolling-demand"])
def test_rolling_observations(tmp_path, monkeypatch, feed):
    at = "2026-12-22T05:42:30Z"
    doc = (
        {"metadata": {"datasets": ["FREQ"]}, "data": [dict(measurementTime=at, frequency=50.1)]}
        if feed == "FREQ"
        else [dict(startTime="2026-12-22T05:40:00Z", demand=30000, recordType="VD")]
    )
    body = json.dumps(doc).encode()
    calls = []

    def fetch(client, guard, state, provider, url, params):
        calls.append((url, params))
        return body, dict(receipt(len(calls)), sha256=hashlib.sha256(body).hexdigest())

    monkeypatch.setattr(live, "fetch", fetch)
    now = datetime(2026, 12, 22, 6, tzinfo=UTC)
    result = live.collect(None, Guard(tmp_path), None, feed, now, {})
    assert result["added"] == 1 and calls[0][1]["from"] == "2026-12-21T07:00:00Z"
    assert live.collect(None, Guard(tmp_path), None, feed, now, result)["added"] == 0
    assert calls[1][1]["from"] == "2026-12-22T05:00:00Z"
    saved = pl.read_parquet(next(tmp_path.rglob("*.parquet")))
    assert saved["provider_published_at"][0] is None
    assert (saved["interval_end"][0] is None) == (feed == "FREQ")
    with pytest.raises(ValueError):
        live.rolling_frame(
            {
                "metadata": {"datasets": ["FREQ"]},
                "data": [dict(measurementTime=at.replace("30Z", "32Z"), frequency=50.1)],
            },
            "FREQ",
        )
