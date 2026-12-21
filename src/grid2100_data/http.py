"""Bounded, atomic HTTP transfers with validated range resumption."""

import hashlib
import json
import os
import re
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

from .state import utcnow
from .storage import atomic_json, fsync_directory


class PermanentFailure(RuntimeError):
    pass


class TaskFailure(PermanentFailure):
    """A localised problem. Other tasks remain safe to attempt."""


class MissingObject(TaskFailure):
    pass


class TransientFailure(RuntimeError):
    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


class ObjectTransferFailure(TransientFailure):
    """Repeated bad bytes are isolated to this transfer after bounded retries."""


def digest_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024**2), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _matches_receipt(path, receipt):
    return (
        receipt.get("complete") is True
        and path.is_file()
        and path.stat().st_size == receipt.get("bytes")
        and digest_file(path) == receipt.get("sha256")
    )


def local_complete(target):
    """Recover final files and fully received partials before asking for a signed URL.

    A final path always needs local verification, even if its receipt is
    missing. In that case download(None, ...) refuses to overwrite it.
    """
    target = Path(target)
    if target.exists():
        return True
    pending = target.with_name(target.name + ".part.json")
    return pending.exists() and _matches_receipt(
        target.with_name(target.name + ".part"), json.loads(pending.read_text())
    )


def _strong_etag(value):
    # Last-Modified alone is not a strong validator. Multiple revisions may
    # share its second-resolution timestamp.
    if value and len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return value
    return None


def retry_seconds(value):
    if value.isdigit():
        return int(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return 60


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
    request_id=None,
):
    """Resume partial transfers only with an upstream checksum.

    Do not persist signed URLs, credentials or arbitrary response headers.
    A completed object requires its durable receipt and checksum. A crash after
    rename but before queue completion is recovered without another transfer.
    Pass url=None and the original source_id to prohibit network access.
    """
    target = Path(target)
    guard.check()
    target.parent.mkdir(parents=True, exist_ok=True)
    receipt_path = (
        Path(receipt_path) if receipt_path else target.with_name(target.name + ".receipt.json")
    )
    partial = target.with_name(target.name + ".part")
    meta_path = target.with_name(target.name + ".part.json")
    if not source_id:
        if url is None:
            raise ValueError("Offline verification requires the source identifier")
        source_id = url.split("?")[0]

    def verify(path, receipt):
        if (
            receipt.get("source_id") != source_id
            or path.stat().st_size > max_bytes
            or (expected_size is not None and receipt.get("bytes") != expected_size)
            or (sha256 is not None and receipt.get("sha256") != sha256)
            or not _matches_receipt(path, receipt)
        ):
            raise PermanentFailure("Existing artifact failed identity, size or checksum validation")
        if validate:
            validate(path)
        guard.check()

    if target.exists():
        # The file rename may have landed just before the receipt rename.
        record = receipt_path if receipt_path.exists() else meta_path
        if not record.exists():
            raise PermanentFailure("Unmanifested destination exists; manual inspection required")
        receipt = json.loads(record.read_text())
        verify(target, receipt)
        if record == meta_path:
            fsync_directory(target.parent)
            atomic_json(receipt_path, receipt)
            meta_path.unlink()
        return receipt
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    if partial.exists() and meta.get("complete") and meta.get("source_id") == source_id:
        verify(partial, meta)
        os.replace(partial, target)
        fsync_directory(target.parent)
        atomic_json(receipt_path, meta)
        meta_path.unlink()
        return meta
    if url is None:
        raise PermanentFailure("No completed local transfer available for offline recovery")
    offset = (
        partial.stat().st_size if partial.exists() and meta.get("source_id") == source_id else 0
    )
    validator = _strong_etag(meta.get("etag"))
    # A server ETag cannot validate the bytes of a torn local partial.
    # Without an upstream digest restart just this object, retaining the remote job.
    if offset and not sha256:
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
            raise MissingObject("HTTP 404; expected source object is unavailable")
        if response.status_code == 416:
            # Do not append or publish an unvalidated partial after an invalid range.
            partial.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
            raise TransientFailure("Range no longer valid; bounded object will restart")
        if response.status_code in (408, 429) or response.status_code >= 500:
            retry = response.headers.get("Retry-After", "60")
            raise TransientFailure(f"HTTP {response.status_code}", retry_seconds(retry))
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
            if not offset or not match or int(match[1]) != offset:
                raise PermanentFailure("Server returned an inconsistent byte range")
            end, total = int(match[2]), int(match[3])
            length = response.headers.get("content-length")
            if (
                end != total - 1
                or end < offset
                or (length is not None and int(length) != total - offset)
            ):
                raise PermanentFailure("Server returned an inconsistent byte range length")
            if validator and _strong_etag(response.headers.get("etag")) != validator and not sha256:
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
        if not offset and partial.exists():
            # Range ignored or If-Range failed. Durably discard the old bytes
            # before installing the new validator, including on power loss.
            partial.unlink()
            fsync_directory(partial.parent)
        meta = dict(
            source_id=source_id,
            etag=_strong_etag(response.headers.get("etag")),
            last_modified=response.headers.get("last-modified"),
            request_started_at=meta.get("request_started_at", started) if offset else started,
            latest_request_started_at=started,
            resumed_from_bytes=offset,
            complete=False,
        )
        if request_id:
            meta["request_id"] = request_id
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
                received_at = utcnow()
                stream.flush()
                os.fsync(stream.fileno())
        except requests.exceptions.ChunkedEncodingError:
            # Requests can detect truncation before the length check below.
            raise ObjectTransferFailure("Truncated response") from None
        except requests.RequestException as exc:
            raise TransientFailure(type(exc).__name__) from None
        if (total is not None and received != total) or (
            expected_size is not None and received != expected_size
        ):
            raise ObjectTransferFailure("Truncated response")
        checksum = digest_file(partial)
        if sha256 and checksum != sha256:
            partial.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
            raise ObjectTransferFailure("Source checksum mismatch; corrupt partial discarded")
        if validate:
            validate(partial)
        meta.update(bytes=received, sha256=checksum, received_at=received_at, complete=True)
        guard.check()
        atomic_json(meta_path, meta)
        os.replace(partial, target)
        fsync_directory(target.parent)
        atomic_json(receipt_path, meta)
        meta_path.unlink()
        return meta
