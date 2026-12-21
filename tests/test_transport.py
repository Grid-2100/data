"""Offline crash windows for HTTP resumption and archive protection."""

import hashlib
import json
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from requests.structures import CaseInsensitiveDict

from grid2100_data import http
from grid2100_data.state import State
from grid2100_data.storage import BudgetExceeded, reserve_space

GUARD = SimpleNamespace(check=lambda **kwargs: None)


def response(body, *, status=200, headers=None):
    def get(url, **kwargs):
        return nullcontext(
            SimpleNamespace(
                status_code=status,
                headers=CaseInsensitiveDict({"Content-Length": str(len(body)), **(headers or {})}),
                iter_content=lambda size: [body],
            )
        )

    return SimpleNamespace(get=get)


def test_restart_after_range_fallback_cannot_mix_revisions(tmp_path, monkeypatch):
    target = tmp_path / "asset"
    part = tmp_path / "asset.part"
    meta = tmp_path / "asset.part.json"
    part.write_bytes(b"old")
    meta.write_text(json.dumps({"source_id": "object", "etag": '"old"'}))
    write = http.atomic_json

    def kill_after_recording_new_identity(path, value):
        write(path, value)
        if path == meta and value.get("etag") == '"new"':
            raise InterruptedError

    monkeypatch.setattr(http, "atomic_json", kill_after_recording_new_identity)
    args = dict(guard=GUARD, source_id="object", max_bytes=20)
    with pytest.raises(InterruptedError):
        http.download(
            "url", target, **args, session=response(b"new data", headers={"ETag": '"new"'})
        )
    monkeypatch.setattr(http, "atomic_json", write)

    def get(url, **kwargs):
        assert "Range" not in kwargs["headers"]
        return response(b"new data").get(url, **kwargs)

    http.download("url", target, **args, session=SimpleNamespace(get=get))
    assert target.read_bytes() == b"new data"


@pytest.mark.parametrize("validator", ['W/"weak"', '"strong"'])
def test_validator_cannot_resume_without_checksum(tmp_path, validator):
    (tmp_path / "asset.part").write_bytes(b"old")
    (tmp_path / "asset.part.json").write_text(
        json.dumps({"source_id": "object", "etag": validator, "last_modified": "same second"})
    )

    def get(url, **kwargs):
        assert "Range" not in kwargs["headers"]
        return response(b"replacement").get(url, **kwargs)

    http.download(
        "url",
        tmp_path / "asset",
        guard=GUARD,
        source_id="object",
        max_bytes=20,
        session=SimpleNamespace(get=get),
    )
    assert (tmp_path / "asset").read_bytes() == b"replacement"


@pytest.mark.parametrize(
    ("etag", "content_range"),
    [('"other"', "bytes 3-5/6"), ('"original"', "bytes 3-4/6")],
)
def test_invalid_resume_cannot_publish_unverified_prefix(tmp_path, etag, content_range):
    (tmp_path / "asset.part").write_bytes(b"abc")
    (tmp_path / "asset.part.json").write_text(
        json.dumps({"source_id": "object", "etag": '"original"'})
    )
    with pytest.raises(http.PermanentFailure):
        http.download(
            "url",
            tmp_path / "asset",
            guard=GUARD,
            source_id="object",
            max_bytes=6,
            session=response(
                b"def", status=206, headers={"ETag": etag, "Content-Range": content_range}
            ),
        )
    assert not (tmp_path / "asset").exists()
    assert (tmp_path / "asset.part").read_bytes() == b"abc"


@pytest.mark.parametrize("phase", ["before_rename", "after_rename", "after_receipt"])
def test_completed_recovery_rechecks_source_size_and_hash(tmp_path, phase):
    target = tmp_path / "asset"
    data = b"abc"
    checksum = hashlib.sha256(data).hexdigest()
    (target if phase != "before_rename" else tmp_path / "asset.part").write_bytes(data)
    record = tmp_path / ("asset.receipt.json" if phase == "after_receipt" else "asset.part.json")
    record.write_text(json.dumps(dict(complete=True, bytes=3, sha256=checksum, source_id="object")))
    assert http.local_complete(target)
    args = dict(guard=GUARD, source_id="object", max_bytes=5)
    with pytest.raises(http.PermanentFailure):
        http.download(None, target, expected_size=4, **args)
    with pytest.raises(http.PermanentFailure):
        http.download(None, target, sha256="wrong", **args)
    http.download(None, target, expected_size=3, sha256=checksum, **args)
    assert target.read_bytes() == data
    assert (tmp_path / "asset.receipt.json").exists()


def test_corrupt_partial_and_absent_target_cannot_fall_through_to_network(tmp_path):
    target = tmp_path / "asset"
    args = dict(guard=GUARD, source_id="object", max_bytes=5, session=SimpleNamespace())
    assert not http.local_complete(target)
    with pytest.raises(http.PermanentFailure):
        http.download(None, target, **args)
    (tmp_path / "asset.part").write_bytes(b"bad")
    (tmp_path / "asset.part.json").write_text(
        json.dumps(dict(complete=True, bytes=3, sha256="wrong", source_id="object"))
    )
    assert not http.local_complete(target)
    with pytest.raises(http.PermanentFailure):
        http.download(None, target, **args)


def test_receipt_records_transfer_end_before_local_processing(tmp_path, monkeypatch):
    clock = ["receiving"]
    monkeypatch.setattr(http, "utcnow", lambda: clock[0])

    def validate(path):
        clock[0] = "validated"

    result = http.download(
        "url",
        tmp_path / "file",
        guard=GUARD,
        max_bytes=8,
        session=response(b"test"),
        validate=validate,
    )
    assert result["received_at"] == "receiving"
    assert clock[0] == "validated"


def test_landlock_uses_archive_fd_if_path_changes_before_confinement(tmp_path):
    code = """
import os,sys
from pathlib import Path
from grid2100_data.storage import restrict_writes
root=Path(sys.argv[1])
archive,detached,state=(root/n for n in ['archive','detached','state'])
archive.mkdir()
state.mkdir()
fd=os.open(archive,os.O_RDONLY|os.O_DIRECTORY)
archive.rename(detached)
archive.mkdir()
restrict_writes([fd,state])
os.fstat(fd)
(state/'status').touch()
(detached/'allowed').touch()
try:
    (archive/'forbidden').touch()
except PermissionError:
    pass
else:
    raise AssertionError('replacement archive was writable')
"""
    subprocess.run(
        [sys.executable, "-B", "-c", code, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        timeout=10,
        check=True,
    )


@pytest.mark.parametrize("sparse", [False, True])
def test_budget_counts_sparse_space_and_small_file_blocks(tmp_path, sparse):
    root = tmp_path / "archive"
    root.mkdir()
    for i in range(16):
        with (root / str(i)).open("wb") as f:
            if sparse:
                f.truncate(1024**2)
            else:
                f.write(b"x")
    files = [p.stat() for p in root.iterdir()]
    apparent = sum(s.st_size for s in files)
    allocated = sum(s.st_blocks * 512 for s in files)
    budget = max(apparent, allocated)
    guard = SimpleNamespace(
        root=root, check=GUARD.check, config={"archive": {"budget_bytes": budget}}
    )
    with pytest.raises(BudgetExceeded):
        reserve_space(State(tmp_path / "state"), guard, "cams", 1)
