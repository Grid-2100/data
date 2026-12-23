import hashlib
import json
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from grid2100_data.series import archive, history, prices, reference
from grid2100_data.state import State


class Guard:
    def __init__(self, root):
        self.root = root

    def check(self):
        pass

    def path(self, relative):
        return self.root / relative


def test_civil_day_lengths():
    for day, width in ((date(2026, 3, 29), 46), (date(2026, 10, 25), 50)):
        assert prices.midnight(day + timedelta(days=1)) - prices.midnight(day) == timedelta(
            minutes=30 * width
        )
        df, report = prices.elexon(b'{"metadata":{"datasets":["DISEBSP"]},"data":[]}', day)
        assert df.is_empty() and report["missing"] == width


def test_mid_separate_providers_and_zero():
    row = dict(
        dataset="MID",
        startTime="2026-12-01T00:00:00Z",
        settlementDate="2026-12-01",
        settlementPeriod=1,
        dataProvider="APXMIDP",
        price=-10,
        volume=52,
    )
    other = dict(row, dataProvider="N2EXMIDP", price=0, volume=0)
    df, report = prices.elexon(json.dumps(dict(data=[row, other])), date(2026, 12, 1), True)
    assert df["price"].to_list() == [-10, 0] and len(report) == 2
    with pytest.raises(ValueError):
        prices.elexon(json.dumps(dict(data=[row, row])), date(2026, 12, 1), True)


def test_auction_gap():
    df, report = prices.auction(
        b"Date,Delivery Period,Price\n2026-01-01,00:00 - 01:00,-3.5\n2026-01-01,02:00 - 03:00,1\n"
    )
    assert df.height == 2 and report["missing"] == 1


def test_repeated_hour():
    rows = [
        dict(_id=i, IMRP_Date="2026-10-25 00:00:00", Settlement_Period=str(i), IMRP_Amount="45")
        for i in range(1, 26)
    ]
    df, _ = reference.reference_price(json.dumps(dict(result=dict(total=25, records=rows))), 0)
    assert df["interval_start"].n_unique() == 25
    assert df["interval_start"].min() == datetime(2026, 10, 24, 23, tzinfo=UTC)
    assert df["interval_end"].max() == datetime(2026, 10, 26, tzinfo=UTC)


def test_school_weights():
    df, report = reference.schools(
        b"Local_Authority,Multiplier,Date,School_Holiday\nAlpha,0.4,01/09/2024,1\nBeta,0.6,01/09/2024,0\nTotal,1,01/09/2024,0.4\n"
    )
    assert df["Date"][0] == date(2024, 9, 1)
    assert report["max_share_error"] == report["max_weight_error"] == 0


def test_history_partitions():
    jobs = list(history.jobs(date(2026, 12, 22)))
    assert len(jobs) == 9865
    assert len(set((k, json.dumps(p)) for k, _, p in jobs)) == len(jobs)
    for k, _, p in jobs:
        if k == "octopus-agile-import":
            assert (date.fromisoformat(p["end"]) - date.fromisoformat(p["start"])).days * 48 <= 1500
        else:
            assert 1 <= p["days"] <= 7


def test_agile_pagination_and_region():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    obj = dict(
        count=1,
        next="more",
        results=[
            dict(
                valid_from="2026-01-01T00:00:00Z",
                valid_to="2026-01-01T00:30:00Z",
                value_inc_vat=21,
                value_exc_vat=20,
                payment_method=None,
            )
        ],
    )
    args = (prices.AGILE, "A", start, start + timedelta(days=1))
    with pytest.raises(ValueError):
        prices.agile(json.dumps(obj), *args)
    df, meta = prices.agile(json.dumps(dict(obj, next=None)), *args)
    assert df["region"][0] == "A" and meta["missing"] == 47


def test_replay_during_parquet_write(tmp_path, monkeypatch):
    calls = []

    def fetch(client, guard, state, provider, url, params, limit):
        calls.append(url)
        return b'{"rates":1}', dict(
            url=url,
            parameters=params or {},
            received_at="2026-12-22T05:00:00Z",
            sha256=hashlib.sha256(b'{"rates":1}').hexdigest(),
        )

    monkeypatch.setattr(archive, "fetch", fetch)
    guard = Guard(tmp_path)
    state = State(tmp_path)

    def run():
        return archive.store(
            None,
            guard,
            state,
            key="electricity/history/2026-12-22/elexon/mid/2026/01/01",
            dataset="elexon-mid",
            provider="elexon",
            url="https://example.test/",
            convert=lambda data: (pl.DataFrame({"price": [1]}), {}),
            fixed=True,
        )

    def interrupt(*args):
        raise InterruptedError

    with monkeypatch.context() as interruption:
        interruption.setattr(archive, "parquet", interrupt)
        with pytest.raises(InterruptedError):
            run()
    assert run() == run() and len(calls) == 1
    guard.path(run()["raw"]).write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        run()


def test_changed_price_and_duplicate_poll(tmp_path, monkeypatch):
    guard = Guard(tmp_path)
    state = State(tmp_path)

    def run(i, value):
        body = json.dumps({"price": value}).encode()
        record = dict(
            url="test",
            parameters={},
            received_at=f"2026-12-22T05:0{i}:00Z",
            sha256=hashlib.sha256(body).hexdigest(),
        )
        monkeypatch.setattr(archive, "fetch", lambda *args: (body, record))
        return archive.store(
            None,
            guard,
            state,
            key="electricity/live/elexon-mid",
            dataset="elexon-mid",
            provider="elexon",
            url="test",
            convert=lambda data: (pl.DataFrame([json.loads(data)]), {}),
        )

    first = run(0, 1)
    assert run(1, 1) == first
    updated = run(2, 2)
    assert updated["parquet"] == "standardised/electricity/live/elexon-mid/2026/12/22.parquet"
    df = pl.read_parquet(guard.path(updated["parquet"]))
    assert df["price"].to_list() == [1, 2] and df["received_at"].dt.minute().to_list() == [0, 2]


def test_failed_feed_isolated_and_reported(tmp_path):
    state = State(tmp_path)
    poll = archive.Poll(state, "reference")

    def fail():
        raise ValueError("invalid table")

    poll.check("failed", fail)
    poll.check(
        "valid", lambda: dict(received_at="2026-01-01T00:00:00Z", manifest="file.json", rows=42)
    )
    with pytest.raises(SystemExit):
        poll.finish()
    saved = archive.read(poll.path)
    assert saved["phase"] == "degraded" and saved["feeds"]["valid"]["rows"] == 42
    assert saved["errors"] == {"failed": "invalid table"}


def test_ons_gas_layout():
    import io
    import zipfile

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as book:
        book.writestr("xl/sharedStrings.xml", "<sst><si><t>SAP, Actual Day</t></si></sst>")
        header = '<row><c r="B1" t="s"><v>0</v></c></row>'
        rows = "".join(
            f'<row><c r="A{i + 2}"><v>{43101 + i}</v></c><c r="B{i + 2}"><v>1.5</v></c><c r="C{i + 2}"><v>3.1</v></c></row>'
            for i in range(365)
        )
        book.writestr("xl/worksheets/sheet2.xml", "<worksheet>" + header + rows + "</worksheet>")
    df, report = reference.gas(stream.getvalue())
    assert report["first"] == "2018-01-01" and report["missing_dates"] == 0
    assert df["sap_p_per_kwh"][0] == 1.5 and df["rolling_7d_p_per_kwh"][0] == 3.1


def test_incorrect_policy_edition():
    with pytest.raises(ValueError, match="Oxford edition"):
        reference.policy(b"wrong data")


def test_operational_report(tmp_path):
    from scripts.health import report

    state = State(tmp_path)
    task = state.add("series-history", "octopus-agile-import", 1, {"day": "sample"})
    state.update(task, attempts=1)
    (tmp_path / "health-series-history.json").write_text(
        '{"phase":"backfill","updated_at":"2026-12-22T09:00:00Z"}'
    )
    now = datetime(2026, 12, 22, 12, tzinfo=UTC)
    row = list(report(tmp_path, now))[0]
    assert row["retrying"] == 1 and "check heartbeat" in row["attention"]
    state.update(task, status="blocked")
    assert list(report(tmp_path, now))[0]["blocked"] == 1


@pytest.mark.parametrize("missing", ["raw", "manifest", "parquet", "digest"])
def test_price_evidence_repaired(tmp_path, monkeypatch, missing):
    guard, state = Guard(tmp_path), State(tmp_path)
    body = b'{"data":[]}'
    times = iter(["2026-12-22T21:00:00Z", "2026-12-22T22:00:00Z"])

    def fetch(client, guard, state, provider, url, params, limit):
        return body, dict(
            url=url,
            parameters=params,
            received_at=next(times),
            sha256=hashlib.sha256(body).hexdigest(),
        )

    monkeypatch.setattr(archive, "fetch", fetch)

    def run():
        return prices.market(None, guard, state, "elexon-mid", date(2026, 12, 22))

    first = run()
    if missing == "digest":
        guard.path(first["raw"]).write_bytes(b"wrong")
    else:
        guard.path(first[missing]).unlink()
    new = run()
    assert new["missing_evidence_for"] == first["manifest"]
    assert new["received_at"] != first["received_at"] and archive.intact(guard, new)


@pytest.mark.parametrize("rollover", [False, True])
def test_live_replay_independent_of_poll(tmp_path, monkeypatch, rollover):
    from grid2100_data.series import live

    guard, state = Guard(tmp_path), State(tmp_path)
    calls = []

    def fetch(client, guard, state, provider, url, params, limit):
        calls.append(url)
        body = json.dumps(dict(count=0, results=[], next=None, version=len(calls))).encode()
        return body, dict(
            url=url,
            parameters=params,
            received_at=f"2026-12-{21 + len(calls)}T00:00:00Z",
            sha256=hashlib.sha256(body).hexdigest(),
        )

    monkeypatch.setattr(archive, "fetch", fetch)

    def run(offset):
        start = datetime(2026, 12, 22 + offset, tzinfo=UTC)
        return prices.tariff(
            None, guard, state, prices.AGILE, "A", start, start + timedelta(days=2)
        )

    with monkeypatch.context() as patch:
        patch.setattr(archive, "parquet", lambda *a: (_ for _ in ()).throw(InterruptedError))
        with pytest.raises(InterruptedError):
            run(0)
    poll = archive.Poll(state, "live")
    if rollover:
        live.recover(guard, state, poll)
        assert not poll.feeds and not poll.errors and len(calls) == 1
    poll.check("agile-A", lambda: run(int(rollover)))
    assert not poll.errors and len(calls) == 2
    assert not list(tmp_path.rglob("pending-*.json"))
    saved = sorted(tmp_path.glob("manifests/electricity/live/*/????/??/??/*.json"))
    assert [archive.read(p)["received_at"] for p in saved] == [
        "2026-12-22T00:00:00Z",
        "2026-12-23T00:00:00Z",
    ]
    assert poll.feeds["agile-A"]["checked_at"] >= archive.read(saved[-1])["validated_at"]
