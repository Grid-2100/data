import zipfile
from datetime import UTC, datetime
from types import SimpleNamespace

import polars as pl
import pytest

from grid2100_data.power import frequency as freq
from grid2100_data.state import State


@pytest.mark.parametrize(
    "stamp,month,clock",
    [
        ("01/01/2014 00:00:00", "2014-01", "unconfirmed"),
        ("2018-07-01 01:00:00 +0100", "2018-07", "explicit offset"),
        ("2026-11-01 00:00:00", "2026-11", "GMT"),
    ],
)
def test_neso_clock(tmp_path, stamp, month, clock):
    path = tmp_path / "data.zip"
    with zipfile.ZipFile(path, "w") as f:
        f.writestr("freq.csv", f"dtm,f\n{stamp},50.01\n{stamp},50.02\n")
    guard = SimpleNamespace(path=tmp_path.joinpath, check=lambda: None)
    rec = dict(received_at="2026-12-23T10:00:00Z", sha256="1" * 64)
    info = freq.convert(guard, freq.MONTH, dict(month=month), path, "test", rec)
    df = pl.read_parquet(tmp_path / "standardised/test.parquet")
    assert info["duplicate_times"] == 1 and info["clock"] == clock
    expected = (
        None
        if clock == "unconfirmed"
        else datetime.fromisoformat(month + "-01").replace(tzinfo=UTC)
    )
    assert df["valid_time"][0] == expected
    assert info["missing_intervals"] == (30 if month == "2026-11" else 31) * 86400 - 1
    assert df["received_at"][0] == datetime.fromisoformat(rec["received_at"])


def test_month_discovery_is_idempotent(tmp_path):
    state = State(tmp_path)
    row = dict(
        url="https://api.neso.energy/dataset/aa/resource/bb/download/fnew-2026-11.csv",
        name="November 2026 – Historic Frequency Data",
        id="bb",
    )
    data = dict(
        name="system-frequency-data",
        license_title="NESO Open Data Licence",
        license_url="link",
        resources=[row],
    )
    for today in ("2026-12-03", "2026-12-04"):
        freq.seed(state, today)
        freq.expand(state, dict(cutoff=today), dict(result=data))
    counts = dict(state.db.execute("select kind,count(*) from tasks group by kind"))
    assert counts == {freq.MONTH: 1, freq.DAY: 2, "frequency-index": 2}
    row["url"] = "https://example.org/fnew-2026-11.csv"
    with pytest.raises(ValueError):
        freq.expand(state, dict(cutoff=today), dict(result=data))


def test_date_only_frequency_requires_midnight_evidence(tmp_path):
    path = tmp_path / "month.csv"
    path.write_text("dtm,f\n2026-11-01,50.03\n2026-11-01 00:00:01,50.02\n")
    df, _ = freq.monthly(path, "2026-11")
    assert df["valid_time"][0] == datetime(2026, 11, 1, tzinfo=UTC)
    path.write_text("dtm,f\n2026-11-01,50.03\n2026-11-02 00:00:01,50.02\n")
    with pytest.raises(ValueError):
        freq.monthly(path, "2026-11")
