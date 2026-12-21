"""Offline ERA5 replay tests. Receipts represent objects checked by download()."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from grid2100_data.http import PermanentFailure
from grid2100_data.provenance import finish_manifest, prepare_manifest, verify_manifest
from grid2100_data.storage import atomic_json

TASK = {"id": "example"}
PATH = "manifests/era5/example.json"
MARKER = dict(task_id=TASK["id"], manifest=PATH)


@pytest.fixture
def guard(tmp_path):
    return SimpleNamespace(path=tmp_path.joinpath)


def receipt(key):
    return dict(source_id=key, complete=True, bytes=33, sha256="a" * 64, received_at="original")


def arco_object(key):
    return dict(path="raw/arco/" + key, receipt=receipt("https://example.org/" + key))


def arco():
    return dict(
        task_id=TASK["id"],
        selection={"variable": "t2m"},
        source_url="https://example.org",
        source_objects=[arco_object(key) for key in ("time/0", "t2m/11.137.164")],
        valid_time_start="2024-10-22T00:00:00+00:00",
        valid_time_end_exclusive="2026-01-01T00:00:00+00:00",
    )


def cds():
    return dict(
        task_id=TASK["id"],
        dataset="example",
        request={"variable": ["temperature"]},
        source_path="raw/example.grib",
        request_id="original-job",
        receipt=receipt("cds:example"),
    )


@pytest.mark.parametrize("source", [cds, arco])
def test_resume_after_commit_and_preserve_completed_manifest(guard, source):
    prepare_manifest(guard, PATH, source())
    marker = dict(MARKER, source_digest=verify_manifest(guard, PATH, TASK))
    # The worker dies after commit and before the external completion record.
    pending = prepare_manifest(guard, PATH, source())
    assert verify_manifest(guard, PATH, TASK, marker) == pending["source_digest"]
    finish_manifest(guard, PATH, pending, "snapshot", "original validation")
    path = guard.path(PATH)
    original = path.read_bytes()
    inode = path.stat().st_ino
    incoming = source()
    if "receipt" in incoming:
        incoming["receipt"]["received_at"] = "later"
        incoming["request_id"] = None
    else:
        incoming["source_objects"].reverse()
    saved = prepare_manifest(guard, PATH, incoming)
    assert verify_manifest(guard, PATH, TASK, marker) == marker["source_digest"]
    finish_manifest(guard, PATH, saved, "snapshot", "different validation")
    with pytest.raises(PermanentFailure, match="snapshot"):
        finish_manifest(guard, PATH, saved, "another snapshot", "validation")
    with pytest.raises(PermanentFailure, match="no matching ingestion marker"):
        verify_manifest(guard, PATH, TASK)
    assert path.read_bytes() == original
    assert path.stat().st_ino == inode


@pytest.mark.parametrize("source", [cds, arco])
def test_replaced_bytes_rejected_even_with_rebuilt_manifest(guard, source):
    original = prepare_manifest(guard, PATH, source())
    marker = dict(MARKER, source_digest=verify_manifest(guard, PATH, TASK))
    changed = source()
    item = changed if "receipt" in changed else changed["source_objects"][-1]
    item["receipt"]["sha256"] = "b" * 64
    with pytest.raises(PermanentFailure, match="different source"):
        prepare_manifest(guard, PATH, changed)
    path = guard.path(PATH)
    assert json.loads(path.read_text()) == original
    path.unlink()
    prepare_manifest(guard, PATH, changed)
    with pytest.raises(PermanentFailure, match="Committed ERA5 source digest"):
        verify_manifest(guard, PATH, TASK, marker)


@pytest.mark.parametrize("source", [cds, arco])
def test_legacy_commit_needs_preexisting_record(guard, source):
    previous = source()
    previous.pop("request_id", None)
    atomic_json(guard.path(PATH), previous)
    incoming = source()
    if "source_objects" in incoming:
        incoming["source_objects"].append(arco_object("time/8"))
    saved = prepare_manifest(guard, PATH, incoming)
    assert saved == previous
    verify_manifest(guard, PATH, TASK, MARKER)
    finish_manifest(guard, PATH, saved, "legacy", "validated")
    assert prepare_manifest(guard, PATH, incoming)["icechunk_snapshot"] == "legacy"
    verify_manifest(guard, PATH, TASK, MARKER)
    guard.path(PATH).unlink()
    prepare_manifest(guard, PATH, incoming)
    with pytest.raises(PermanentFailure, match="legacy"):
        verify_manifest(guard, PATH, TASK, MARKER)


def test_legacy_arco_additional_time_checks_cannot_hide_a_changed_object(guard):
    prior = arco()
    atomic_json(guard.path(PATH), prior)
    for key in ("time/0", "t2m/11.137.164", "t2m/11.137.165"):
        updated = deepcopy(prior)
        updated["source_objects"].append(arco_object("time/8"))
        extra = arco_object(key)
        extra["receipt"]["sha256"] = "b" * 64
        updated["source_objects"].append(extra)
        with pytest.raises(PermanentFailure):
            prepare_manifest(guard, PATH, updated)


def test_manifest_and_marker_must_match(guard):
    info = prepare_manifest(guard, PATH, cds())
    with pytest.raises(PermanentFailure, match="different task"):
        verify_manifest(guard, PATH, {"id": "other"})
    marker = dict(MARKER, manifest="other", source_digest=info["source_digest"])
    with pytest.raises(PermanentFailure, match="different task or manifest"):
        verify_manifest(guard, PATH, TASK, marker)
    with pytest.raises(PermanentFailure, match="different source"):
        prepare_manifest(guard, PATH, dict(cds(), request_id="another-job"))
    info["request"]["variable"] = ["different"]
    atomic_json(guard.path(PATH), info)
    with pytest.raises(PermanentFailure, match="manifest source digest"):
        verify_manifest(guard, PATH, TASK)


def test_recovery_does_not_invent_a_new_receipt_for_identical_bytes(guard):
    source = cds()
    source["receipt"]["request_id"] = source["request_id"]
    with pytest.raises(PermanentFailure, match="request ID"):
        prepare_manifest(guard, PATH, dict(source, request_id="unrelated"))
    prepare_manifest(guard, PATH, source)
    marker = dict(MARKER, source_digest=verify_manifest(guard, PATH, TASK))
    guard.path(PATH).unlink()
    source["receipt"]["received_at"] = "later"
    prepare_manifest(guard, PATH, source)
    with pytest.raises(PermanentFailure, match="Committed ERA5 source digest"):
        verify_manifest(guard, PATH, TASK, marker)
