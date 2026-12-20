"""Bounded, atomic HTTP transfers with validated range resumption."""

import hashlib
import json
import os
import re
import time
from pathlib import Path

import requests

from .state import utcnow
from .storage import atomic_json, fsync_directory


class PermanentFailure(RuntimeError):
    pass


class TransientFailure(RuntimeError):
    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


def digest_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024**2), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(
    url,
    target,
    *,
    guard,
    expected_size=None,
    sha256=None,
    max_bytes,
    headers=None,
    source_id=None,
    validate=None,
    heartbeat=None,
    session=None,
    receipt_path=None,
):
    """Resume only a pinned/checksummed object or an unchanged strong validator.

    Do not persist signed URLs, credentials or arbitrary response headers.
    A completed object requires its durable receipt and checksum. A crash after
    rename but before queue completion is recovered without another transfer.
    """
    target = Path(target)
    guard.check()
    target.parent.mkdir(parents=True, exist_ok=True)
    receipt_path = (
        Path(receipt_path) if receipt_path else target.with_name(target.name + ".receipt.json")
    )
    partial = target.with_name(target.name + ".part")
    meta_path = target.with_name(target.name + ".part.json")
    source_id = source_id or url.split("?")[0]
    if target.exists() and receipt_path.exists():
        receipt = json.loads(receipt_path.read_text())
        if receipt["source_id"] == source_id and target.stat().st_size == receipt["bytes"]:
            if digest_file(target) == receipt["sha256"] and (
                sha256 is None or receipt["sha256"] == sha256
            ):
                if validate:
                    validate(target)
                return receipt
        raise PermanentFailure("Existing completed artifact failed identity/checksum validation")
    # If rename landed before its receipt, the pending receipt contains complete
    # hash/receipt information and can safely finish that narrow crash window.
    if target.exists() and meta_path.exists():
        pending = json.loads(meta_path.read_text())
        if (
            pending.get("complete")
            and pending.get("source_id") == source_id
            and digest_file(target) == pending["sha256"]
        ):
            if validate:
                validate(target)
            atomic_json(receipt_path, pending)
            meta_path.unlink()
            return pending
    if target.exists():
        raise PermanentFailure("Unmanifested destination exists; manual inspection required")
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    if partial.exists() and meta.get("complete") and meta.get("source_id") == source_id:
        checksum = digest_file(partial)
        if checksum == meta.get("sha256") and (sha256 is None or checksum == sha256):
            if validate:
                validate(partial)
            guard.check()
            os.replace(partial, target)
            fsync_directory(target.parent)
            atomic_json(receipt_path, meta)
            meta_path.unlink()
            return meta
    if meta.get("source_id") != source_id:
        partial.unlink(missing_ok=True)
        meta = {}
    offset = partial.stat().st_size if partial.exists() else 0
    validator = meta.get("etag") or meta.get("last_modified")
    if offset and not (sha256 or validator):
        partial.unlink()
        offset = 0
    request_headers = dict(headers or {})
    request_headers["Accept-Encoding"] = "identity"
    if offset:
        request_headers["Range"] = f"bytes={offset}-"
        if validator:
            request_headers["If-Range"] = validator
    started = utcnow()
    client = session or requests.Session()
    # requests strips Authorization on cross-host redirects. The original
    # credential is supplied only to the explicitly configured provider host.
    try:
        response = client.get(
            url, headers=request_headers, stream=True, timeout=(10, 60), allow_redirects=True
        )
    except requests.RequestException as exc:
        raise TransientFailure(type(exc).__name__) from None
    with response as response:
        if response.status_code in (401, 403, 400):
            raise PermanentFailure(
                f"HTTP {response.status_code}; credentials, terms or request need attention"
            )
        if response.status_code == 404:
            raise PermanentFailure("HTTP 404; expected source object is unavailable")
        if response.status_code == 416:
            # Do not append or publish an unvalidated partial after an invalid range.
            partial.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
            raise TransientFailure("Range no longer valid; bounded object will restart")
        if response.status_code == 429 or response.status_code >= 500:
            retry = response.headers.get("Retry-After", "0")
            raise TransientFailure(
                f"HTTP {response.status_code}", int(retry) if retry.isdigit() else 60
            )
        if response.status_code not in (200, 206):
            raise PermanentFailure(f"Unexpected HTTP status {response.status_code}")
        if response.headers.get("content-encoding", "identity") not in ("identity", ""):
            raise PermanentFailure(
                "Compressed HTTP transfer would invalidate byte-range accounting"
            )
        if response.status_code == 206:
            match = re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
            )
            if not match or int(match[1]) != offset:
                raise PermanentFailure("Server returned an inconsistent byte range")
            total = int(match[3])
            if (
                validator
                and (response.headers.get("etag") or response.headers.get("last-modified"))
                != validator
                and not sha256
            ):
                raise PermanentFailure("Source validator changed during resumed transfer")
        else:
            offset = 0
            total = (
                int(response.headers["content-length"])
                if "content-length" in response.headers
                else None
            )
        if total is not None and (
            total > max_bytes or (expected_size is not None and total != expected_size)
        ):
            raise PermanentFailure("Unexpected or excessive object size")
        etag = response.headers.get("etag")
        if etag and etag.startswith("W/"):
            etag = None
        meta = dict(
            source_id=source_id,
            etag=etag,
            last_modified=response.headers.get("last-modified"),
            request_started_at=meta.get("request_started_at", started),
            latest_request_started_at=started,
            resumed_from_bytes=offset,
            complete=False,
        )
        atomic_json(meta_path, meta)
        received = offset
        last_check = time.monotonic()
        try:
            with partial.open("ab" if offset else "wb") as stream:
                for chunk in response.iter_content(1024**2):
                    guard.check()
                    received += len(chunk)
                    if received > max_bytes or (
                        expected_size is not None and received > expected_size
                    ):
                        raise PermanentFailure("Transfer exceeded object bound")
                    stream.write(chunk)
                    if heartbeat and time.monotonic() - last_check > 10:
                        heartbeat(received)
                        last_check = time.monotonic()
                stream.flush()
                os.fsync(stream.fileno())
        except requests.RequestException as exc:
            raise TransientFailure(type(exc).__name__) from None
        if (total is not None and received != total) or (
            expected_size is not None and received != expected_size
        ):
            raise TransientFailure("Truncated response")
        checksum = digest_file(partial)
        if sha256 and checksum != sha256:
            partial.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
            raise TransientFailure("Source checksum mismatch; corrupt partial discarded")
        if validate:
            validate(partial)
        meta.update(bytes=received, sha256=checksum, received_at=utcnow(), complete=True)
        guard.check()
        atomic_json(meta_path, meta)
        os.replace(partial, target)
        fsync_directory(target.parent)
        atomic_json(receipt_path, meta)
        meta_path.unlink()
        return meta
