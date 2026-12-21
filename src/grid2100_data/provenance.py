"""Bind ERA5 Icechunk commits to the source bytes verified by download()."""

import hashlib
import json
import re

from .http import PermanentFailure
from .state import canonical, utcnow
from .storage import atomic_json


def _object(receipt):
    if (
        receipt["complete"] is not True
        or receipt["bytes"] <= 0
        or not re.fullmatch("[0-9a-f]{64}", receipt["sha256"])
    ):
        raise PermanentFailure("Invalid ERA5 source receipt")
    return receipt["source_id"], receipt["bytes"], receipt["sha256"]


def _identity(record):
    """Ignore transfer times and retries. Keep the original receipts on replay."""
    if "source_objects" not in record:
        job = record["receipt"].get("request_id")
        if job is not None and record.get("request_id") != job:
            raise PermanentFailure("ERA5 request ID differs from its source receipt")
        return dict(
            task_id=record["task_id"],
            dataset=record["dataset"],
            request=record["request"],
            source_path=record["source_path"],
            source=_object(record["receipt"]),
        )
    objects = {}
    for item in record["source_objects"]:
        if "sparse_fill" in item:
            if (
                record["selection"]["variable"] != "sst"
                or item["sparse_fill"] != "NaN"
                or item["http_status"] != 404
                or "/sst/" not in item["path"]
            ):
                raise PermanentFailure("Invalid sparse SST provenance")
            source = ("sparse_fill", item["evidence"])
        else:
            source = _object(item["receipt"])
        if objects.setdefault(item["path"], source) != source:
            raise PermanentFailure("Conflicting ERA5 source receipts for the same object")
    if not objects:
        raise PermanentFailure("Missing ARCO source objects")
    return dict(
        task_id=record["task_id"],
        source_url=record["source_url"],
        selection=record["selection"],
        valid_time_start=record["valid_time_start"],
        valid_time_end_exclusive=record["valid_time_end_exclusive"],
        objects=objects,
    )


def _digest(record):
    # Bind the original receipts, including their clocks and job IDs. Even if
    # identical bytes are later retrieved, a new receipt cannot be substituted
    # for a lost original. Completion fields are added after the atomic commit.
    source = {
        key: value
        for key, value in record.items()
        if key not in ("source_digest", "icechunk_snapshot", "completed_at", "validation")
    }
    return hashlib.sha256(canonical(source).encode()).hexdigest()


def _read(path):
    if not path.is_file():
        raise PermanentFailure("Missing ERA5 manifest")
    record = json.loads(path.read_text())
    identity = _identity(record)
    if "source_digest" in record and record["source_digest"] != _digest(record):
        raise PermanentFailure("ERA5 manifest source digest mismatch")
    return record, identity


def prepare_manifest(guard, relative_path, initial):
    """Durably record sources before commit. A previous record is never replaced."""
    path = guard.path(relative_path)
    incoming = _identity(initial)
    if not path.exists():
        record = dict(initial, source_digest=_digest(initial))
        atomic_json(path, record)
        return record
    prior, original = _read(path)
    if "source_digest" not in prior and "objects" in original and "objects" in incoming:
        # Legacy ARCO checked time/0 only. Today's additional time-coordinate
        # checks must neither change its receipt history nor hide a changed tile.
        for key in incoming["objects"].keys() - original["objects"].keys():
            if re.fullmatch(r".+/time/[1-9][0-9]*", key):
                del incoming["objects"][key]
    if incoming != original or (
        prior.get("request_id")
        and initial.get("request_id")
        and prior["request_id"] != initial["request_id"]
    ):
        raise PermanentFailure("Existing ERA5 manifest describes a different source")
    return prior


def verify_manifest(guard, relative_path, task, marker=None):
    """Compute the commit digest or verify a recovered commit before returning it."""
    record, _ = _read(guard.path(relative_path))
    if record["task_id"] != task["id"]:
        raise PermanentFailure("ERA5 manifest refers to a different task")
    digest = _digest(record)
    if marker is None:
        if "icechunk_snapshot" in record:
            raise PermanentFailure("Completed ERA5 manifest has no matching ingestion marker")
    elif marker.get("task_id") != task["id"] or marker.get("manifest") != str(relative_path):
        raise PermanentFailure("ERA5 ingestion marker refers to a different task or manifest")
    elif "source_digest" in marker:
        if marker["source_digest"] != digest:
            raise PermanentFailure("Committed ERA5 source digest mismatch")
    elif "source_digest" in record:
        # A legacy commit must have its original, pre-digest record. A newly
        # reconstructed manifest cannot establish which bytes it ingested.
        raise PermanentFailure("Missing original manifest for legacy ERA5 commit")
    return digest


def finish_manifest(guard, relative_path, initial, snapshot, validation):
    """Complete a pending manifest exactly once, including after a commit crash."""
    path = guard.path(relative_path)
    record, _ = _read(path)
    if record != initial:
        raise PermanentFailure("ERA5 manifest changed during ingestion")
    if "icechunk_snapshot" in record:
        if record["icechunk_snapshot"] != snapshot:
            raise PermanentFailure("ERA5 manifest snapshot differs from the recovered commit")
        return
    record.update(icechunk_snapshot=snapshot, validation=validation, completed_at=utcnow())
    atomic_json(path, record)
