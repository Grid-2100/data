"""Provider-specific acquisition. No credentials or signed URLs enter manifests."""

import hashlib
import json
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numcodecs
import numpy as np
import pyarrow.parquet as pq
import requests

from .copernicus import ADS, CDS, copernicus_client, copernicus_key
from .copernicus import job_id as checked_id
from .http import PermanentFailure, TransientFailure, download, retry_seconds
from .provenance import finish_manifest, prepare_manifest
from .state import utcnow
from .storage import atomic_json, file_lock
from .weather import LEVELS, PROJECT, SPECS, epoch, ingest_arco, ingest_grib, ingest_static

ARCO_BASE = "https://arco.datastores.ecmwf.int/cadl-arco-geo-002/arco/reanalysis_era5_single_levels/sfc/geoChunked.zarr"
ARCO_METADATA = PROJECT / "docs/diagnostics/arco-pilot-metadata-2026-12-20.json"


class Deferred(RuntimeError):
    pass


@contextmanager
def provider_slot(state, provider, guard):
    # Single HF worker. Both ERA5 and CAMS hold the same lock over their network work.
    lock = (
        file_lock(state.root / "locks/copernicus.lock")
        if provider == "copernicus"
        else nullcontext()
    )
    with lock:
        guard.check()
        if state.remaining(provider):
            raise Deferred("Provider cooldown in effect")
        try:
            yield
        except (TransientFailure, requests.RequestException) as exc:
            delay = getattr(exc, "retry_after", 0)
            response = getattr(exc, "response", None)
            if response is not None and response.status_code in (408, 429, 500, 502, 503, 504):
                delay = max(delay, retry_seconds(response.headers.get("Retry-After", "60")))
            if delay:
                state.cooldown(provider, delay)
            raise


def credentials(config, endpoint):
    paths = config["credentials"]
    if endpoint == ADS:
        for path in [
            paths.get("ads_file"),
            Path.home() / ".config/grid-2100/adsapirc",
            Path.home() / ".adsapirc",
        ]:
            if path and Path(path).expanduser().is_file():
                return Path(path).expanduser()
    return Path(paths["cds_file"]).expanduser()


def account_idle(config):
    for endpoint in (CDS, ADS):
        client = copernicus_client(endpoint, credentials(config, endpoint))
        if client.get_jobs(limit=1, status=["accepted", "running"]).json["jobs"]:
            raise Deferred("Another Copernicus request is active")


def check_outstanding(state, task):
    # A killed process releases its flock, but its submitted request can still be live.
    row = state.db.execute(
        """
        SELECT id FROM tasks WHERE id<>? AND kind IN ('cds','ads')
        AND status IN ('running','pending','blocked')
        AND submitting_at IS NOT NULL AND remote_job IS NULL LIMIT 1
    """,
        (task["id"],),
    ).fetchone()
    if row:
        raise Deferred("Unresolved Copernicus submission, inspect the queue")


def pv_validate(path):
    # Check the footer and decode bounded record batches; do not clean or alter
    # public upstream values, known gaps or bad-data annotations.
    parquet = pq.ParquetFile(path)
    if set(parquet.schema_arrow.names) != {"ss_id", "datetime_GMT", "generation_Wh"}:
        raise PermanentFailure("Unexpected UK PV Parquet schema")
    count = 0
    for batch in parquet.iter_batches(batch_size=65536):
        count += batch.num_rows
    if count != parquet.metadata.num_rows:
        raise PermanentFailure("Incomplete Parquet decode")


def acquire_pv(task, state, guard, config, heartbeat):
    with provider_slot(state, "hf", guard):
        return _acquire_pv(task, state, guard, config, heartbeat)


def _acquire_pv(task, state, guard, config, heartbeat):
    p = task["payload"]
    root = f"raw/ocf/uk-pv/{p['revision']}"
    path = guard.path(root + "/" + p["path"])
    token_path = Path(config["credentials"]["hf_token_file"]).expanduser()
    token = token_path.read_text().strip()

    def validate(path):
        if p["path"].endswith(".parquet"):
            pv_validate(path)
        if not p.get("sha256"):
            source = json.loads(
                (PROJECT / "docs/diagnostics/provider-probes-2026-12-20.json").read_text()
            )["huggingface"]
            if source["sha"] != p["revision"]:
                raise PermanentFailure("PV source revision mismatch")
            expected = next(item["oid"] for item in source["files"] if item["path"] == p["path"])
            digest = hashlib.sha1(f"blob {p['size']}\0".encode(), usedforsecurity=False)
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024**2), b""):
                    digest.update(block)
            if digest.hexdigest() != expected:
                raise PermanentFailure("PV Git blob checksum mismatch")

    receipt = download(
        f"https://huggingface.co/datasets/openclimatefix/uk_pv/resolve/{p['revision']}/{p['path']}",
        path,
        guard=guard,
        expected_size=p["size"],
        sha256=p.get("sha256"),
        max_bytes=p["size"],
        headers={"Authorization": "Bearer " + token},
        source_id=f"hf:openclimatefix/uk_pv@{p['revision']}:{p['path']}",
        validate=validate,
        heartbeat=heartbeat,
        receipt_path=guard.path(f"manifests/uk-pv/receipts/{task['id']}.json"),
    )
    manifest = dict(
        task_id=task["id"],
        provider="Open Climate Fix / Hugging Face",
        revision=p["revision"],
        path=str(path.relative_to(guard.root)),
        receipt=receipt,
        validation="SHA-256 where upstream supplies it; Parquet fully decoded in bounded batches",
        licence="CC-BY-4.0",
        publication_time=None,
        provider_publication_time=None,
    )
    if p["path"].endswith(".parquet"):
        f = pq.ParquetFile(path)
        manifest.update(rows=f.metadata.num_rows, schema=str(f.schema_arrow))
    atomic_json(guard.path(f"manifests/uk-pv/{task['id']}.json"), manifest)
    return dict(bytes=receipt["bytes"], path=manifest["path"], revision=p["revision"])


def normalized_request(request):
    return {
        k: tuple(map(float, v))
        if k == "area"
        else sorted(str(x) for x in (v if isinstance(v, list) else [v]))
        for k, v in request.items()
    }


def cds_request(payload):
    start = datetime.fromisoformat(payload["start"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(payload["end_exclusive"].replace("Z", "+00:00"))
    if payload["product"] == "static":
        variables = json.loads((PROJECT / "config/acquisition-plan.json").read_text())[
            "era5_static_variables"
        ]
    else:
        variables = [SPECS[payload["product"]][n]["name"] for n in payload["variables"]]
    days = sorted(
        {
            f"{(start + timedelta(hours=h)).day:02d}"
            for h in range(int((end - start).total_seconds()) // 3600)
        }
    )
    times = sorted(
        {
            f"{(start + timedelta(hours=h)).hour:02d}:00"
            for h in range(int((end - start).total_seconds()) // 3600)
        }
    )
    if (end - timedelta(seconds=1)).month != start.month:
        raise PermanentFailure("CDS task must fit within one month")
    request = dict(
        product_type=["reanalysis"],
        variable=variables,
        year=[str(start.year)],
        month=[f"{start.month:02d}"],
        day=days,
        time=times,
        area=[63, -16, 47, 6],
        data_format="grib",
        download_format="unarchived",
    )
    if payload["product"] == "pressure":
        request["pressure_level"] = [str(x) for x in LEVELS]
    return request


def reconcile_submission(client, task, state, request, dataset):
    """Recover the response/SQLite crash window without blindly submitting twice."""
    matches = []
    for item in client.get_jobs(limit=30, sortby="-created").json.get("jobs", []):
        remote = client.get_remote(checked_id(item["jobID"]))
        info = remote.json
        if info.get("processID") != dataset:
            continue
        if task.get("submitting_at") and info.get("created", "") < task["submitting_at"][:19]:
            continue
        actual = info.get("metadata", {}).get("request", {}).get("ids", {})
        if normalized_request(actual) == normalized_request(request):
            matches.append(item["jobID"])
    if len(matches) != 1:
        raise PermanentFailure(
            "Ambiguous interrupted Copernicus submission; inspect account jobs before explicit retry"
        )
    state.update(task["id"], remote_job=matches[0])
    return client.get_remote(matches[0])


def resume_or_submit(client, task, state, request, dataset, config):
    if task.get("remote_job"):
        return client.get_remote(checked_id(task["remote_job"]))
    if task.get("submitting_at"):
        return reconcile_submission(client, task, state, request, dataset)
    check_outstanding(state, task)
    account_idle(config)
    process = client.get_process(dataset)
    state.update(task["id"], submitting_at=utcnow())
    try:
        remote = process.submit(request)
    except requests.HTTPError as exc:
        status = getattr(exc.response, "status_code", None)
        # Only an explicit rejection of this POST establishes no job was created.
        if (
            status in (400, 401, 403, 404, 413, 422, 429)
            and getattr(exc.request, "method", None) == "POST"
        ):
            state.update(task["id"], submitting_at=None)
            if status == 429:
                raise TransientFailure(
                    "Copernicus submission rate limited",
                    retry_seconds(exc.response.headers.get("Retry-After", "60")),
                ) from None
        raise
    state.update(task["id"], remote_job=checked_id(remote.request_id))
    return remote


def retrieve(
    task, state, guard, config, heartbeat, dataset, request, path, max_bytes, validate=None
):
    """Serialize both stores through download. Local conversion can overlap the next job."""
    from .http import local_complete

    source_id = f"{task['kind']}:{task['id']}"
    rel = (
        f"manifests/cams/gb/{task['id']}.json"
        if task["kind"] == "ads"
        else f"manifests/era5/{task['id']}.json"
    )
    complete = local_complete(path)
    if not complete and guard.path(rel).exists():
        raise PermanentFailure(
            "Manifest exists without complete source bytes, inspect archive before resubmission"
        )
    if complete:
        receipt = download(
            None, path, guard=guard, max_bytes=max_bytes, source_id=source_id, validate=validate
        )
        return receipt, receipt.get("request_id") or task.get("remote_job")
    endpoint = ADS if task["kind"] == "ads" else CDS
    heartbeat({"waiting_for": "copernicus.lock"})
    with provider_slot(state, "copernicus", guard):
        guard.check()
        client = copernicus_client(endpoint, credentials(config, endpoint))
        remote = resume_or_submit(client, task, state, request, dataset, config)
        checked_id(remote.request_id)
        deadline = time.monotonic() + 3600
        while True:
            guard.check()
            status = remote.status
            heartbeat({"provider_status": status, "request_id": remote.request_id})
            if status == "successful":
                break
            if status not in ("accepted", "running"):
                raise PermanentFailure(
                    f"Copernicus request ended with status {status}, review before resubmission"
                )
            if time.monotonic() >= deadline:
                raise Deferred("Provider still preparing the saved request")
            time.sleep(30)
        result = remote.get_results()
        receipt = download(
            result.location,
            path,
            guard=guard,
            max_bytes=max_bytes,
            expected_size=result.content_length,
            request_id=remote.request_id,
            validate=validate,
            source_id=source_id,
            heartbeat=heartbeat,
        )
        return receipt, remote.request_id


def acquire_cds(task, state, guard, config, heartbeat):
    p = task["payload"]
    product = p["product"]
    dataset = (
        "reanalysis-era5-pressure-levels"
        if product == "pressure"
        else "reanalysis-era5-single-levels"
    )
    request = cds_request(p)
    path = guard.path(
        f"raw/ecmwf/era5/{product}/{p['start'][:4]}/{p['start'][5:7]}/{task['id']}.grib"
    )
    receipt, job_id = retrieve(
        task, state, guard, config, heartbeat, dataset, request, path, 1024**3
    )
    manifest_rel = f"manifests/era5/{task['id']}.json"
    initial = dict(
        task_id=task["id"],
        provider="ECMWF / Copernicus CDS",
        dataset=dataset,
        request_id=job_id,
        request=request,
        source_path=str(path.relative_to(guard.root)),
        receipt=receipt,
        provider_publication_time=None,
        forecast_reference_time="Preserved in GRIB and Icechunk _provenance arrays",
        stage="raw_and_standardised",
    )
    initial = prepare_manifest(guard, manifest_rel, initial)
    snapshot = (ingest_static if product == "static" else ingest_grib)(
        task, path, guard, config, manifest_rel
    )
    finish_manifest(
        guard,
        manifest_rel,
        initial,
        snapshot,
        "Every GRIB message, coordinate, field, level and valid time checked; Icechunk read-back samples equal decoded float32 values",
    )
    stage = guard.path(f"staging/{task['id']}/decoded.float32")
    stage.unlink(missing_ok=True)
    return dict(bytes=receipt["bytes"], icechunk_snapshot=snapshot, manifest=manifest_rel)


def acquire_arco(task, state, guard, config, heartbeat):
    heartbeat({"waiting_for": "copernicus.lock"})
    with provider_slot(state, "copernicus", guard):
        guard.check()
        check_outstanding(state, task)
        account_idle(config)
        buffer, start, y0, y1, x0, x1, sources = fetch_arco(task, guard, config, heartbeat)
    p = task["payload"]
    end = start + buffer.shape[0] * 3600
    manifest_rel = f"manifests/era5/{task['id']}.json"
    manifest = dict(
        task_id=task["id"],
        provider="ECMWF official ARCO",
        source_url=ARCO_BASE,
        source_objects=sources,
        selection=p,
        valid_time_start=datetime.fromtimestamp(start, timezone.utc).isoformat(),
        valid_time_end_exclusive=datetime.fromtimestamp(end, timezone.utc).isoformat(),
        provider_publication_time=None,
        forecast_reference_time=None,
        expver=None,
        revision_notice="No immutable upstream global snapshot is advertised; individual object checksums/ETags and receipts are retained.",
        stage="raw_and_standardised",
    )
    manifest = prepare_manifest(guard, manifest_rel, manifest)
    snapshot = ingest_arco(
        task, buffer, start, slice(y0, y1), slice(x0, x1), guard, config, manifest_rel
    )
    finish_manifest(
        guard,
        manifest_rel,
        manifest,
        snapshot,
        "Source chunk shapes/coordinates checked; finite-value checks and lossless Icechunk sample read-back passed",
    )
    return dict(
        bytes=sum(x["receipt"]["bytes"] for x in sources),
        icechunk_snapshot=snapshot,
        manifest=manifest_rel,
    )


_arco_validated = {}


def verify_arco(client, headers, md, coordinates, guard):
    """Recheck the live schema and coordinates per worker, at least every six hours."""
    keys = tuple(x["path"].split("assessment-2026-12-20/")[-1] for x in coordinates)
    if time.monotonic() < _arco_validated.get(keys, 0):
        return

    def read(key):
        guard.check()
        body = bytearray()
        with client.get(
            f"{ARCO_BASE}/{key}",
            headers=headers,
            stream=True,
            timeout=(10, 60),
            allow_redirects=False,
        ) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise PermanentFailure("Unexpected ARCO metadata response")
            for chunk in response.iter_content(65536):
                body.extend(chunk)
                if len(body) > 2 * 1024**2:
                    raise PermanentFailure("Excessive ARCO metadata response")
        return body

    live = json.loads(read(".zmetadata"))["metadata"]
    for name in ("latitude", "longitude", "time", *SPECS["single"]):
        label = f"{name}/.zarray"
        if label not in md:
            continue
        before, after = md[label], live[label].copy()
        if name not in ("latitude", "longitude") and after["shape"][0] >= before["shape"][0]:
            after["shape"][0] = before["shape"][0]
        attrs = f"{name}/.zattrs"
        if after != before or live[attrs] != md[attrs]:
            raise PermanentFailure("Live ARCO field definition differs from pinned metadata")
    for key, item in zip(keys, coordinates, strict=True):
        if hashlib.sha256(read(key)).hexdigest() != item["receipt"]["sha256"]:
            raise PermanentFailure("Live ARCO coordinate object differs from verified local object")
    _arco_validated[keys] = time.monotonic() + 6 * 3600


def fetch_arco(task, guard, config, heartbeat):
    p = task["payload"]
    metadata = json.loads(ARCO_METADATA.read_text())
    md = metadata["metadata"]
    name = p["variable"]
    source = md[name + "/.zarray"]
    if (
        source["chunks"] != [67584, 4, 4]
        or source["dtype"] != "<f4"
        or source["filters"] is not None
        or source["order"] != "C"
        or md[name + "/.zattrs"]["GRIB_paramId"] != SPECS["single"][name]["grib_parameter_id"]
        or md[name + "/.zattrs"]["units"] != SPECS["single"][name]["units"]
    ):
        raise PermanentFailure("ARCO layout changed; review the new metadata before continuing")
    base_rel = "raw/ecmwf/era5-arco/assessment-2026-12-20"
    metadata_path = guard.path(base_rel + "/.zmetadata")
    if not metadata_path.exists():
        atomic_json(metadata_path, metadata)
    elif json.loads(metadata_path.read_text()) != metadata:
        raise PermanentFailure("Local ARCO metadata differs from the pinned edition")
    headers = {"Authorization": "Bearer " + copernicus_key(CDS, credentials(config, CDS))}
    client = requests.Session()
    sources = []

    def fetch(array, key):
        m = md[array + "/.zarray"]
        target = guard.path(f"{base_rel}/{array}/{key}")
        receipt = download(
            f"{ARCO_BASE}/{array}/{key}",
            target,
            guard=guard,
            max_bytes=16 * 1024**2,
            headers=headers,
            source_id=f"{ARCO_BASE}/{array}/{key}",
            session=client,
            heartbeat=heartbeat,
        )
        decoded = numcodecs.get_codec(m["compressor"]).decode(target.read_bytes())
        values = np.frombuffer(decoded, dtype=m["dtype"])
        expected = int(np.prod(m["chunks"]))
        if values.size != expected:
            raise PermanentFailure("Unexpected decoded ARCO chunk size")
        sources.append(dict(path=str(target.relative_to(guard.root)), receipt=receipt))
        return values.reshape(m["chunks"])

    latitude = fetch("latitude", "0")[:721]
    longitude = fetch("longitude", "0")[:1440]
    time_zero = int(fetch("time", "0")[0])
    if (
        time_zero != epoch("1940-01-01T00:00:00Z")
        or not np.array_equal(latitude, np.arange(-90, 90.001, 0.25))
        or not np.array_equal(longitude, np.arange(-180, 180, 0.25))
    ):
        raise PermanentFailure("ARCO coordinate convention changed")
    y0, y1 = p["latitude_indices"]
    x0, x1 = p["longitude_indices"]
    start = max(epoch(config["era5"]["start"]), time_zero + p["time_chunk"] * 67584 * 3600)
    end = min(
        epoch(config["era5"]["arco_end_exclusive"]),
        time_zero + (p["time_chunk"] + 1) * 67584 * 3600,
    )
    # Time coordinate chunks and data chunks use different lengths.
    first_hour = (start - time_zero) // 3600
    stop_hour = (end - time_zero) // 3600
    width = md["time/.zarray"]["chunks"][0]
    for block in range(first_hour // width, (stop_hour - 1) // width + 1):
        lo = max(first_hour, block * width)
        hi = min(stop_hour, (block + 1) * width)
        axis = fetch("time", str(block))[lo - block * width : hi - block * width]
        if not np.array_equal(axis, time_zero + np.arange(lo, hi) * 3600):
            raise PermanentFailure("Unexpected ARCO hourly time axis")
    verify_arco(client, headers, md, sources, guard)
    coord_count = len(sources)
    count = (end - start) // 3600
    if count <= 0:
        raise PermanentFailure("Empty ARCO task interval")
    offset = (start - time_zero) // 3600 - p["time_chunk"] * 67584
    buffer = np.full((count, y1 - y0, x1 - x0), np.nan, dtype="f4")
    # These indices follow the actual ascending coordinates verified by the pilot,
    # not legacy GRIB attributes embedded in the Zarr metadata.
    for y in range(y0, y1, 4):
        for x in range(x0, x1, 4):
            key = f"{p['time_chunk']}.{(548 + y) // 4}.{(656 + x) // 4}"
            data = fetch(name, key)
            height, width = min(4, y1 - y), min(4, x1 - x)
            buffer[:, y - y0 : y - y0 + height, x - x0 : x - x0 + width] = data[
                offset : offset + count, :height, :width
            ]
            heartbeat(
                {
                    "source_chunks_completed": len(sources) - coord_count,
                    "variable": name,
                    "time_chunk": p["time_chunk"],
                }
            )
    if np.isinf(buffer).any():
        raise PermanentFailure("Infinite ARCO value")
    if name != "sst" and not np.isfinite(buffer).any(axis=(1, 2)).all():
        raise PermanentFailure("All-missing ARCO tile hour for a non-masked field")
    return buffer, start, y0, y1, x0, x1, sources
