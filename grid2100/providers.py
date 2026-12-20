"""Provider-specific acquisition. No credentials or signed URLs enter manifests."""

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numcodecs
import numpy as np
import pyarrow.parquet as pq
import requests
import yaml
from ecmwf.datastores import Client

from .http import PermanentFailure, download
from .state import utcnow
from .storage import atomic_json
from .weather import LEVELS, PROJECT, SPECS, epoch, ingest_arco, ingest_grib, ingest_static

ARCO_BASE = "https://arco.datastores.ecmwf.int/cadl-arco-geo-002/arco/reanalysis_era5_single_levels/sfc/geoChunked.zarr"
ARCO_METADATA = PROJECT / "docs/diagnostics/arco-pilot-metadata-2026-12-20.json"


class Deferred(RuntimeError):
    pass


def copernicus_client(url="https://cds.climate.copernicus.eu/api", credential=None):
    cfg = yaml.safe_load(Path(credential or Path.home() / ".cdsapirc").read_text())
    if url not in [
        "https://cds.climate.copernicus.eu/api",
        "https://ads.atmosphere.copernicus.eu/api",
    ]:
        raise PermanentFailure("Unsupported Copernicus endpoint")
    return Client(url=url, key=cfg["key"], timeout=30, maximum_tries=1, sleep_max=1, progress=False)


def account_idle():
    # This account's token was verified on both official endpoints. Metadata
    # checks do not submit jobs. Never compete with another active request.
    for url in [
        "https://cds.climate.copernicus.eu/api",
        "https://ads.atmosphere.copernicus.eu/api",
    ]:
        if (
            copernicus_client(url)
            .get_jobs(limit=1, status=["accepted", "running"])
            .json.get("jobs")
        ):
            raise Deferred("Another Copernicus request is active")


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
    p = task["payload"]
    root = f"raw/ocf/uk-pv/{p['revision']}"
    path = guard.path(root + "/" + p["path"])
    token_path = Path(config["credentials"]["hf_token_file"]).expanduser()
    token = token_path.read_text().strip()
    validate = pv_validate if p["path"].endswith(".parquet") else None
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
        k: sorted(str(x) for x in (v if isinstance(v, list) else [v])) for k, v in request.items()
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
        remote = client.get_remote(item["jobID"])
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
            "Ambiguous interrupted CDS submission; inspect account jobs before explicit retry"
        )
    state.update(task["id"], remote_job=matches[0])
    return client.get_remote(matches[0])


def acquire_cds(task, state, guard, config, heartbeat):
    p = task["payload"]
    product = p["product"]
    dataset = (
        "reanalysis-era5-pressure-levels"
        if product == "pressure"
        else "reanalysis-era5-single-levels"
    )
    request = cds_request(p)
    client = copernicus_client()
    path = guard.path(
        f"raw/ecmwf/era5/{product}/{p['start'][:4]}/{p['start'][5:7]}/{task['id']}.grib"
    )
    receipt_path = path.with_name(path.name + ".receipt.json")
    if path.exists() and receipt_path.exists():
        receipt = json.loads(receipt_path.read_text())
        # download() also verifies locally before returning; its URL is unused
        # when the completed object is intact.
        receipt = download(
            "https://cds.climate.copernicus.eu/",
            path,
            guard=guard,
            max_bytes=1024**3,
            source_id=f"cds:{task['id']}",
        )
    else:
        if task.get("remote_job"):
            remote = client.get_remote(task["remote_job"])
        elif task.get("submitting_at"):
            remote = reconcile_submission(client, task, state, request, dataset)
        else:
            account_idle()
            state.update(task["id"], submitting_at=utcnow())
            remote = client.get_process(dataset).submit(request)
            state.update(task["id"], remote_job=remote.request_id)
        while True:
            guard.check()
            status = remote.status
            heartbeat({"provider_status": status, "request_id": remote.request_id})
            if status == "successful":
                break
            if status not in ("accepted", "running"):
                raise PermanentFailure(
                    f"CDS request ended with status {status}; review before resubmission"
                )
            time.sleep(30)
        result = remote.get_results()
        receipt = download(
            result.location,
            path,
            guard=guard,
            max_bytes=1024**3,
            source_id=f"cds:{task['id']}",
            heartbeat=heartbeat,
        )
    manifest_rel = f"manifests/era5/{task['id']}.json"
    initial = dict(
        task_id=task["id"],
        provider="ECMWF / Copernicus CDS",
        dataset=dataset,
        request=request,
        source_path=str(path.relative_to(guard.root)),
        receipt=receipt,
        provider_publication_time=None,
        forecast_reference_time="Preserved in GRIB and Icechunk _provenance arrays",
        stage="raw_and_standardised",
    )
    atomic_json(guard.path(manifest_rel), initial)
    snapshot = (ingest_static if product == "static" else ingest_grib)(
        task, path, guard, config, manifest_rel
    )
    initial.update(
        icechunk_snapshot=snapshot,
        validation="Every GRIB message, coordinate, field, level and valid time checked; Icechunk read-back samples equal decoded float32 values",
        completed_at=utcnow(),
    )
    atomic_json(guard.path(manifest_rel), initial)
    stage = guard.path(f"staging/{task['id']}/decoded.float32")
    stage.unlink(missing_ok=True)
    return dict(bytes=receipt["bytes"], icechunk_snapshot=snapshot, manifest=manifest_rel)


def acquire_arco(task, state, guard, config, heartbeat):
    account_idle()
    p = task["payload"]
    metadata = json.loads(ARCO_METADATA.read_text())
    md = metadata["metadata"]
    name = p["variable"]
    source = md[name + "/.zarray"]
    if (
        source["chunks"] != [67584, 4, 4]
        or source["dtype"] != "<f4"
        or source["filters"] is not None
    ):
        raise PermanentFailure("ARCO layout changed; review the new metadata before continuing")
    base_rel = "raw/ecmwf/era5-arco/assessment-2026-12-20"
    metadata_path = guard.path(base_rel + "/.zmetadata")
    if not metadata_path.exists():
        atomic_json(metadata_path, metadata)
    credential = yaml.safe_load((Path.home() / ".cdsapirc").read_text())
    headers = {"Authorization": "Bearer " + credential["key"]}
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
                    "source_chunks_completed": len(sources) - 3,
                    "variable": name,
                    "time_chunk": p["time_chunk"],
                }
            )
    if np.isinf(buffer).any():
        raise PermanentFailure("Infinite ARCO value")
    if name != "sst" and not np.isfinite(buffer).any():
        raise PermanentFailure("All-missing ARCO tile for a non-masked field")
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
    atomic_json(guard.path(manifest_rel), manifest)
    snapshot = ingest_arco(
        task, buffer, start, slice(y0, y1), slice(x0, x1), guard, config, manifest_rel
    )
    manifest.update(
        icechunk_snapshot=snapshot,
        completed_at=utcnow(),
        validation="Source chunk shapes/coordinates checked; finite-value checks and lossless Icechunk sample read-back passed",
    )
    atomic_json(guard.path(manifest_rel), manifest)
    return dict(
        bytes=sum(x["receipt"]["bytes"] for x in sources),
        icechunk_snapshot=snapshot,
        manifest=manifest_rel,
    )
