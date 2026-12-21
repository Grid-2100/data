"""Failure-path tests: interruption, idempotency, confinement and commit recovery."""

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from grid2100_data.http import PermanentFailure, TransientFailure, download
from grid2100_data.state import State
from grid2100_data.storage import ArchiveGuard, BudgetExceeded, StorageUnavailable, reserve_space

ROOT = Path(__file__).resolve().parents[1]


def test_time_offsets_are_normalized_without_changing_the_instant():
    from grid2100_data.reader import timestamp
    from grid2100_data.weather import epoch

    for parse in (epoch, timestamp):
        assert parse("2001-01-01T13:00:00+01:00") == parse("2001-01-01T12:00:00Z")
        assert parse("2001-01-01T12:00:00") == parse("2001-01-01T12:00:00Z")


class Guard:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.config = {"archive": {"budget_bytes": 10**9}}

    def check(self, **kwargs):
        pass

    def path(self, name):
        return self.root / name


@contextmanager
def server(body, *, slow=False, bad_range=False, corrupt=False, advertised_size=None):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            start = int(self.headers.get("Range", "bytes=0-").split("=")[1].split("-")[0])
            requests.append(
                dict(range=self.headers.get("Range"), if_range=self.headers.get("If-Range"))
            )
            data = body if not corrupt else bytes([body[0] ^ 1]) + body[1:]
            self.send_response(206 if start else 200)
            self.send_header("ETag", '"fixed-object"')
            self.send_header("Content-Length", str((advertised_size or len(body)) - start))
            if start:
                self.send_header(
                    "Content-Range", f"bytes {start + int(bad_range)}-{len(body) - 1}/{len(body)}"
                )
            self.end_headers()
            try:
                for offset in range(start, len(body), 65536):
                    self.wfile.write(data[offset : offset + 65536])
                    self.wfile.flush()
                    if slow:
                        time.sleep(0.01)
            except (BrokenPipeError, ConnectionResetError):
                pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}/object", requests
    finally:
        http.shutdown()
        http.server_close()
        thread.join()


def test_interrupted_http_resumes_and_completed_file_is_idempotent(tmp_path):
    body = bytes(range(256)) * 32768
    checksum = hashlib.sha256(body).hexdigest()
    target = tmp_path / "data.bin"
    with server(body, slow=True) as (url, requests):
        code = """import sys
from grid2100_data.http import download
class Guard:
 def check(self,**kwargs):pass
download(sys.argv[1],sys.argv[2],guard=Guard(),expected_size=int(sys.argv[3]),sha256=sys.argv[4],max_bytes=int(sys.argv[3]),source_id='fixed')
"""
        child = subprocess.Popen(
            [sys.executable, "-c", code, url, str(target), str(len(body)), checksum], cwd=ROOT
        )
        deadline = time.monotonic() + 10
        partial = target.with_name("data.bin.part")
        while time.monotonic() < deadline and (
            not partial.exists() or partial.stat().st_size < 1024**2
        ):
            time.sleep(0.02)
        assert partial.exists() and partial.stat().st_size > 0
        assert not target.exists()
        child.kill()
        child.wait(timeout=5)
        receipt = download(
            url,
            target,
            guard=Guard(tmp_path),
            expected_size=len(body),
            sha256=checksum,
            max_bytes=len(body),
            source_id="fixed",
        )
        assert target.read_bytes() == body
        assert receipt["resumed_from_bytes"] > 0
        assert any(r["range"] for r in requests)
        count = len(requests)
        assert (
            download(
                url,
                target,
                guard=Guard(tmp_path),
                expected_size=len(body),
                sha256=checksum,
                max_bytes=len(body),
                source_id="fixed",
            )
            == receipt
        )
        assert len(requests) == count


def test_checksum_failure_never_publishes(tmp_path):
    body = b"valid" * 10000
    with server(body, corrupt=True) as (url, _):
        with pytest.raises(TransientFailure, match="checksum"):
            download(
                url,
                tmp_path / "data",
                guard=Guard(tmp_path),
                expected_size=len(body),
                sha256=hashlib.sha256(body).hexdigest(),
                max_bytes=len(body),
            )
    assert not (tmp_path / "data").exists()
    assert not (tmp_path / "data.part").exists()


def test_completed_partial_finishes_without_network(tmp_path):
    body = b"already fully received"
    checksum = hashlib.sha256(body).hexdigest()
    (tmp_path / "data.part").write_bytes(body)
    (tmp_path / "data.part.json").write_text(
        json.dumps(
            dict(
                source_id="fixed",
                complete=True,
                sha256=checksum,
                bytes=len(body),
                received_at="2026-12-20T00:00:00Z",
            )
        )
    )
    result = download(
        "http://127.0.0.1:1/not-contacted",
        tmp_path / "data",
        guard=Guard(tmp_path),
        expected_size=len(body),
        sha256=checksum,
        max_bytes=len(body),
        source_id="fixed",
    )
    assert (tmp_path / "data").read_bytes() == body
    assert result["received_at"] == "2026-12-20T00:00:00Z"


def test_inconsistent_range_rejected(tmp_path):
    body = b"abcdefgh" * 1000
    (tmp_path / "data.part").write_bytes(body[:100])
    (tmp_path / "data.part.json").write_text(
        json.dumps(dict(source_id="fixed", etag='"fixed-object"'))
    )
    with server(body, bad_range=True) as (url, _):
        with pytest.raises(PermanentFailure, match="range"):
            download(
                url,
                tmp_path / "data",
                guard=Guard(tmp_path),
                sha256=hashlib.sha256(body).hexdigest(),
                max_bytes=len(body),
                source_id="fixed",
            )
    assert not (tmp_path / "data").exists()


def test_wrong_and_absent_mounts_do_not_create_root(tmp_path, monkeypatch):
    config = {
        "archive_root": str(tmp_path / "mount/data/grid-2100"),
        "archive": {"mountpoint": str(tmp_path / "mount"), "expected_filesystem_uuid": "expected"},
    }
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout="")
    )
    with pytest.raises(StorageUnavailable, match="not mounted"):
        ArchiveGuard(config, create=True)
    assert not (tmp_path / "mount").exists()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0, stdout=json.dumps({"filesystems": [{"uuid": "wrong"}]})
        ),
    )
    with pytest.raises(StorageUnavailable, match="UUID"):
        ArchiveGuard(config, create=True)
    assert not (tmp_path / "mount").exists()


def test_project_budget_counts_other_worker_reservations(tmp_path):
    guard = Guard(tmp_path / "archive")
    guard.config["archive"]["budget_bytes"] = 100_000
    state = State(tmp_path / "state")
    state.db.execute("INSERT INTO reservations VALUES('pv',90000)")
    state.db.commit()
    with pytest.raises(BudgetExceeded):
        reserve_space(state, guard, "era5", 20000)
    assert (
        state.db.execute("SELECT COUNT(*) FROM reservations WHERE lane='era5'").fetchone()[0] == 0
    )


def test_queue_recovers_same_remote_job_and_waits_before_new_work(tmp_path):
    state = State(tmp_path)
    ident = state.add("era5", "cds", 99, {"sample": 1})
    state.add("era5", "arco", 1, {"sample": 2})
    state.update(
        ident, status="running", remote_job="existing-provider-job", next_attempt=time.time() + 300
    )
    state.recover("era5")
    assert state.next("era5") is None
    state.update(ident, next_attempt=0)
    assert state.next("era5")["remote_job"] == "existing-provider-job"
    assert state.add("era5", "cds", 99, {"sample": 1}) == ident
    assert state.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 2


def test_interrupted_submission_matches_existing_request(tmp_path):
    from grid2100_data.providers import reconcile_submission

    state = State(tmp_path)
    ident = state.add("era5", "cds", 1, {"sample": 1})
    request = {"variable": ["temperature"], "year": ["2001"]}
    remote = SimpleNamespace(
        json={
            "processID": "dataset",
            "created": "2026-12-20T18:00:01Z",
            "metadata": {"request": {"ids": request}},
        }
    )

    class Client:
        def get_jobs(self, **kw):
            return SimpleNamespace(json={"jobs": [{"jobID": "already-submitted"}]})

        def get_remote(self, ident):
            return remote

        def get_process(self, *args):
            raise AssertionError("Must not submit a duplicate")

    assert (
        reconcile_submission(
            Client(),
            {"id": ident, "submitting_at": "2026-12-20T18:00:00Z"},
            state,
            request,
            "dataset",
        )
        is remote
    )
    assert (
        state.db.execute("SELECT remote_job FROM tasks WHERE id=?", (ident,)).fetchone()[0]
        == "already-submitted"
    )


def test_landlock_blocks_replacement_archive_path_during_icechunk_commit(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    code = """import os,sys
from pathlib import Path
from grid2100_data.storage import restrict_writes
p=Path(sys.argv[1]);restrict_writes([p])
import icechunk,zarr,numpy as np
r=icechunk.Repository.create(icechunk.local_filesystem_storage(str(p/'store')))
s=r.writable_session('main');g=zarr.group(store=s.store);g.create_array('x',data=np.arange(8));s.commit('initial')
s=r.writable_session('main');g=zarr.open_group(s.store,mode='r+')
print('READY',flush=True);sys.stdin.readline()
try:
 g['x'][:]=3;s.commit('must not write on replacement filesystem')
except Exception:print('DENIED',flush=True)
else:raise SystemExit('unsafe write succeeded')
try:(p/'forbidden').write_text('bad')
except PermissionError:print('INODE_RULE_PASSED',flush=True)
else:raise SystemExit('replacement directory was writable')
"""
    env = dict(os.environ, RUST_LOG="error", OPENBLAS_NUM_THREADS="1")
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(archive)],
        cwd=ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == "READY"
        archive.rename(tmp_path / "detached")
        archive.mkdir()
        output, error = child.communicate("continue\n", timeout=15)
        assert child.returncode == 0, (output, error)
        assert "DENIED" in output and "INODE_RULE_PASSED" in output
        assert list(archive.iterdir()) == []
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_killed_uncommitted_icechunk_writer_preserves_previous_snapshot(tmp_path):
    code = """import sys,os
from pathlib import Path
from grid2100_data.storage import restrict_writes
p=Path(sys.argv[1]);restrict_writes([p])
import icechunk,zarr,numpy as np
r=icechunk.Repository.create(icechunk.local_filesystem_storage(str(p/'store')))
s=r.writable_session('main');g=zarr.group(store=s.store);g.create_array('x',data=np.arange(1024,dtype='f4'),chunks=(128,));s.commit('initial')
s=r.writable_session('main');g=zarr.open_group(s.store,mode='r+');g['x'][:]=-1
os._exit(99)
"""
    env = dict(os.environ, RUST_LOG="error", OPENBLAS_NUM_THREADS="1")
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)], cwd=ROOT, env=env, timeout=15
    )
    assert result.returncode == 99
    import icechunk
    import numpy as np
    import zarr

    repo = icechunk.Repository.open(icechunk.local_filesystem_storage(str(tmp_path / "store")))
    session = repo.readonly_session("main")
    np.testing.assert_array_equal(
        zarr.open_group(session.store, mode="r")["x"][:], np.arange(1024, dtype="f4")
    )


@pytest.mark.parametrize("kind", ["single", "pressure"])
def test_actual_cds_sample_icechunk_roundtrip_and_idempotency(tmp_path, kind):
    import zarr

    from grid2100_data.weather import SPECS, decode_grib, ingest_grib, repository

    sample = ROOT / f"scratch/cds-{kind}-2001-01-01T12.grib"
    if not sample.exists():
        pytest.skip("Local bounded CDS diagnostic fixture is not part of Git")
    config = {
        "era5": {"start": "2001-01-01T12:00:00Z", "allocated_end_exclusive": "2001-01-02T12:00:00Z"}
    }
    task = {
        "id": "integration-" + kind,
        "kind": "cds",
        "payload": {
            "product": kind,
            "variables": list(SPECS[kind]),
            "start": "2001-01-01T12:00:00Z",
            "end_exclusive": "2001-01-01T13:00:00Z",
        },
    }
    guard = Guard(tmp_path)
    from grid2100_data.provenance import prepare_manifest

    prepare_manifest(
        guard,
        "manifests/test.json",
        dict(
            task_id=task["id"],
            dataset="sample",
            request=task["payload"],
            source_path=sample.name,
            receipt=dict(
                source_id="cds:" + task["id"],
                bytes=sample.stat().st_size,
                sha256=hashlib.sha256(sample.read_bytes()).hexdigest(),
                complete=True,
            ),
        ),
    )
    first = ingest_grib(task, sample, guard, config, "manifests/test.json")
    second = ingest_grib(task, sample, guard, config, "manifests/test.json")
    assert first == second
    repo = repository(tmp_path / f"standardised/era5/gb_large/{kind}-levels.icechunk")
    group = zarr.open_group(repo.readonly_session("main").store, mode="r")
    assert group["latitude"][0] == 49 and group["latitude"][-1] == 61.5
    assert group["longitude"][0] == -10 and group["longitude"][-1] == 3.5
    assert len(list(group["_ingest"].group_keys())) == 1
    from grid2100_data.reader import Era5Reader, IncompleteCoverage

    reader = Era5Reader(tmp_path / f"standardised/era5/gb_large/{kind}-levels.icechunk")
    window = reader.read_window(
        next(iter(SPECS[kind])), "2001-01-01T12:00:00Z", "2001-01-01T13:00:00Z"
    )
    assert window["snapshot_id"] == first
    with pytest.raises(IncompleteCoverage):
        reader.read_window(next(iter(SPECS[kind])), "2001-01-01T13:00:00Z", "2001-01-01T14:00:00Z")
    task["payload"]["end_exclusive"] = "2001-01-01T14:00:00Z"
    with pytest.raises(PermanentFailure, match="Incomplete"):
        decode_grib(sample, task, guard, config)


def test_truncated_body_retries_then_quarantines_only_that_object(tmp_path, monkeypatch):
    from grid2100_data import worker
    from grid2100_data.regions import DEFAULT

    state = State(tmp_path)
    config = dict(state_root=tmp_path, acquisition=dict(max_transient_attempts=2))
    first, second = [
        state.add("era5", "arco", i, dict(region=DEFAULT.descriptor(), i=i)) for i in range(2)
    ]
    guard = Guard(tmp_path)
    target = tmp_path / "object"
    monkeypatch.setattr(worker, "reserve_space", lambda *args: 0)
    monkeypatch.setattr(worker.logging, "disable", lambda *_: None)
    monkeypatch.setattr(worker.random, "uniform", lambda *_: 0)

    def fetch(task, *args):
        if task["id"] == second:
            return {"bytes": 1}
        return download(url, target, guard=guard, max_bytes=128, expected_size=128)

    monkeypatch.setattr(worker, "acquire_arco", fetch)
    with server(b"abc", advertised_size=128) as (url, requests):
        before = time.time()
        worker.run(config, guard, "era5")
        row = state.db.execute("SELECT * FROM tasks WHERE id=?", (first,)).fetchone()
        assert row["status"] == "pending" and row["attempts"] == 1
        assert before + 30 <= row["next_attempt"] <= time.time() + 30
        state.update(first, next_attempt=0)
        worker.run(config, guard, "era5")
        assert len(requests) == 2 and not target.exists()
    assert [
        tuple(r) for r in state.db.execute("SELECT status,attempts FROM tasks ORDER BY priority")
    ] == [("quarantined", 2), ("done", 0)]
    os.close(guard.fd)
