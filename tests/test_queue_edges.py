"""Exercise the decisions a worker has to make after recovering its local queue."""

import json
from types import SimpleNamespace

import pytest

from grid2100_data.http import PermanentFailure
from grid2100_data.providers import reconcile_submission
from grid2100_data.state import State


def test_cooldown_never_shortens(tmp_path):
    state = State(tmp_path)
    state.cooldown("copernicus", 3600)
    state.cooldown("copernicus", 10)
    assert state.remaining("copernicus") > 3500


def test_missing_input_cannot_run(tmp_path):
    state = State(tmp_path)
    target = state.add("cams", "ads", 0, {})
    state.db.execute("INSERT INTO inputs VALUES(?,?)", (target, "missing"))
    assert state.next("cams") is None


def test_only_explicit_new_request_forgets_job_and_records_original(tmp_path):
    state = State(tmp_path)
    ident = state.add("cams", "ads", 0, {})
    state.update(ident, status="blocked", remote_job="original", submitting_at="then")
    state.retry(ident)
    assert state.next("cams")["remote_job"] == "original"
    state.update(ident, status="quarantined")
    state.retry(ident, new_request=True)
    entry = state.next("cams")
    assert entry["remote_job"] is entry["submitting_at"] is None
    last = state.db.execute("SELECT detail FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
    assert json.loads(last[0])["previous"] == dict(remote_job="original", submitting_at="then")


@pytest.mark.parametrize("jobs", [[], ["other"], ["shifted"], ["one", "two"]])
def test_reconciliation_requires_exactly_one_matching_job(tmp_path, jobs):
    state = State(tmp_path)
    request = {"variable": ["t2m"]}
    state.add("era5", "cds", 0, request)
    task = state.next("era5")

    def remote(key):
        actual = {"variable": ["sst"]} if key == "shifted" else request
        return SimpleNamespace(
            json=dict(
                processID="other" if key == "other" else "dataset",
                metadata={"request": {"ids": actual}},
            )
        )

    client = SimpleNamespace(
        get_jobs=lambda **_: SimpleNamespace(json={"jobs": [{"jobID": key} for key in jobs]}),
        get_remote=remote,
    )
    with pytest.raises(PermanentFailure, match="Ambiguous"):
        reconcile_submission(client, task, state, request, "dataset")
    assert state.next("era5")["remote_job"] is None
