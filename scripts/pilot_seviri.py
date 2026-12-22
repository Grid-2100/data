# /// script
# requires-python = ">=3.12"
# dependencies = ["eumdac==4.0.0", "rasterio>=1.4,<2", "requests>=2.32"]
# ///
"""One-off HRSEVIRI transport pilot. Keep only a small private JSON record."""

import argparse
import fcntl
import hashlib
import json
import logging
import os
import re
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = json.loads((ROOT / "docs/diagnostics/seviri-pilot-scans.json").read_text())
PRODUCTS = [row[0] for row in SAMPLE["scans"]]
API = "https://api.eumetsat.int"
STORE = API + "/data/download/2.0.0/collections/EO:EUM:DAT:MSG:HRSEVIRI/products/"
TAILOR = API + "/epcs/2.0.0/"
STATE = Path.home() / ".local/state/grid-2100/seviri-pilot.json"
LIMIT = 8 << 20
# Pad gb_large by 0.25 degrees. Data Tailor consumes N,S,W,E.
CHAIN = dict(
    product="HRSEVIRI",
    format="geotiff",
    projection="geographic",
    roi={"NSWE": [61.75, 48.75, -10.25, 3.75]},
    filter={"bands": ["channel_9"]},
)


class PilotError(Exception):
    pass


def utc():
    return datetime.now(UTC).isoformat()


def save(data):
    tmp = STATE.with_suffix(".new")
    with tmp.open("w") as f:
        json.dump(data, f, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)


def probe(get, url, offset, size):
    """Never consume a whole response if the service ignores a range request."""
    end = offset + size - 1
    t = time.monotonic()
    with get(
        url, headers={"Range": f"bytes={offset}-{end}", "Accept-Encoding": "identity"}, stream=True
    ) as response:
        result = dict(offset=offset, status=response.status_code)
        if response.status_code in (401, 403, 429):
            raise PilotError(f"Range request HTTP {response.status_code}")
        if response.status_code != 206:
            return result, None
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
        if (
            not match
            or tuple(map(int, match.groups()[:2])) != (offset, end)
            or int(match[3]) <= end
            or response.headers.get("Content-Encoding", "identity") != "identity"
        ):
            raise PilotError("Incorrect range or encoding")
        body = response.raw.read(size + 1, decode_content=False)
        if len(body) != size:
            raise PilotError("Wrong range length")
        tag = response.headers.get("ETag", "")
        result.update(
            total=int(match[3]),
            bytes=size,
            seconds=round(time.monotonic() - t, 3),
            strong_etag=bool(tag and not tag.startswith("W/")),
            sha256=hashlib.sha256(body).hexdigest(),
        )
        return result, (body, tag)


def ranges(get, product, native=True):
    url = STORE + product
    if native:
        url += "/entry?name=" + product + ".nat"
    results = []
    payloads = []
    # Sample the beginning and two overlapping windows deep in the member.
    for offset in (0, 64 << 20, (64 << 20) + 2048):
        result, payload = probe(get, url, offset, 4096)
        results.append(result)
        if payload is None:
            return dict(verified=False, requests=results)
        payloads.append(payload)
    first, mid, last = [p[0] for p in payloads]
    if (not native and not first.startswith(b"PK")) or (native and first.startswith(b"PK")):
        raise PilotError("Unexpected representation")
    valid = (
        len({r["total"] for r in results}) == 1
        and len({p[1] for p in payloads}) == 1
        and mid[2048:] == last[:2048]
        and mid != last
        and mid != first
    )
    return dict(verified=valid, requests=results)


def check_tiff(body):
    import numpy as np
    from rasterio.io import MemoryFile

    with MemoryFile(body) as mem, mem.open() as ds:
        if (
            ds.driver != "GTiff"
            or ds.count != 1
            or ds.width * ds.height > 4_000_000
            or ds.crs is None
            or not ds.crs.is_geographic
        ):
            raise PilotError("Unexpected GeoTIFF layout")
        west, south, east, north = ds.bounds
        if not (-12 < west <= -10 and 47 < south <= 49 and 3.5 <= east < 6 and 61.5 <= north < 64):
            raise PilotError("Crop does not cover gb_large or is too large")
        pixels = ds.read(1, masked=True)
        values = pixels.compressed()
        if not values.size or not np.isfinite(values).all() or values.min() == values.max():
            raise PilotError("Invalid pixels")
        # Count missing cell centres inside the requested footprint separately
        # from resampling artefacts in the quarter-degree padding.
        rows, cols = np.indices(ds.shape)
        x, y = cols + 0.5, rows + 0.5
        t = ds.transform
        lon, lat = t.a * x + t.b * y + t.c, t.d * x + t.e * y + t.f
        inside = (lon >= -10) & (lon <= 3.5) & (lat >= 49) & (lat <= 61.5)
        missing = np.ma.getmaskarray(pixels) & inside
        return dict(
            shape=list(ds.shape),
            bounds=list(ds.bounds),
            dtype=ds.dtypes[0],
            crs=str(ds.crs),
            valid_pixels=int(values.size),
            gb_centres=int(inside.sum()),
            gb_missing=int(missing.sum()),
            bytes=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
        )


def request(client, token, method, url, **kwargs):
    # Avoid transparent retries of POSTs and prevent credentials in URLs.
    return client.request(
        method, url, auth=token.auth, timeout=(10, 90), allow_redirects=False, **kwargs
    )


def api(call, method, path, **kwargs):
    with call(method, TAILOR + path, **kwargs) as r:
        if not 200 <= r.status_code < 300:
            raise PilotError(f"Data Tailor {method} HTTP {r.status_code}")
        return r.json() if method != "PATCH" else None


def measure(call, data, product):
    jobs = data["jobs"]
    start = time.monotonic()
    fresh = product not in jobs
    if fresh:
        job = jobs[product] = dict(started=utc(), status="submitting")
        save(data)
        reply = api(
            call,
            "POST",
            "customisations",
            files={"product_paths": STORE + product, "chain_config": json.dumps(CHAIN)},
        )
        [job["id"]] = reply["data"]
        job.update(submit_s=round(time.monotonic() - start, 3), status="submitted")
        save(data)
    job = jobs[product]
    if job["status"] == "submitting":
        raise PilotError("Ambiguous submission. Check the private workspace before retry.")
    if job.get("cleaned"):
        if job.get("validation") is None:
            raise PilotError("Previous trial failed. Inspect the checkpoint.")
        return
    ident = job["id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
        raise PilotError("Unexpected job identifier")
    if not fresh:
        job["resumed"] = True
    if "validation" not in job:
        while True:
            status = api(call, "GET", "customisations/" + ident)[ident]
            job["status"] = status["status"]
            if status["status"] in ("DONE", "KILLED", "FAILED", "ERROR"):
                break
            if time.monotonic() - start > 600:
                save(data)
                raise PilotError("Job still active after ten minutes. Resume from checkpoint.")
            time.sleep(3)
        job.update(observed_at=utc(), processing_duration=status.get("processing_duration"))
        if fresh:
            job["ready_s"] = round(time.monotonic() - start, 3)
        save(data)
        if job["status"] == "DONE":
            outputs = [
                x for x in status["output_products"] if x.lower().endswith((".tif", ".tiff"))
            ]
            if len(outputs) != 1:
                raise PilotError("Expected one TIFF. Inspect pilot job before proceeding.")
            download = time.monotonic()
            with call("GET", TAILOR + "download", params={"path": outputs[0]}, stream=True) as r:
                if r.status_code != 200:
                    raise PilotError(f"Output HTTP {r.status_code}")
                body = r.raw.read(LIMIT + 1, decode_content=True)
                if len(body) > LIMIT:
                    raise PilotError("Output exceeds 8 MiB")
            job.update(received_at=utc(), transfer_s=round(time.monotonic() - download, 3))
            job["validation"] = check_tiff(body)
            save(data)
    # Only release this pilot's terminal job. Never touch other workspace entries.
    api(call, "PATCH", "customisations/delete", json={"uuids": [ident]})
    job["cleaned"] = True
    if fresh:
        job["cycle_s"] = round(time.monotonic() - start, 3)
    save(data)
    if job["status"] != "DONE":
        raise PilotError("Pilot job failed. Check chain configuration before continuing.")
    print(product, job.get("cycle_s"), job["validation"]["bytes"], flush=True)


def report(data):
    verified = sum(item["native"]["verified"] for item in data["ranges"].values())
    print(f"Native range checks passed for {verified}/{len(data['ranges'])} products.")
    complete = [j for j in data["jobs"].values() if j.get("cleaned") and j.get("validation")]
    cycles = [j["cycle_s"] for j in complete if "cycle_s" in j]
    if not cycles:
        return
    seconds = statistics.mean(cycles)
    size = statistics.mean(j["validation"]["bytes"] for j in complete)
    print(f"{len(complete)} validated crops, {len(cycles)} uninterrupted timings.")
    print(
        f"Serial mean {seconds:.2f} s, median {statistics.median(cycles):.2f} s, "
        f"range {min(cycles):.2f}–{max(cycles):.2f} s. Mean TIFF {size:.0f} bytes."
    )
    if len(cycles) == len(PRODUCTS):
        print(
            f"582,720 slots at these rates would transfer {582720 * size / 1e9:.1f} GB "
            f"and take {582720 * seconds / 86400:.1f} days serially, "
            f"{582720 * seconds / 259200:.1f} days with ideal three-way concurrency."
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit",
        type=int,
        choices=range(13),
        default=0,
        help="Cumulative number of cuts, zero tests ranges only",
    )
    args = parser.parse_args()
    if len(PRODUCTS) != 12 or len(set(PRODUCTS)) != 12:
        raise PilotError("Unexpected sample")
    if not (Path.home() / ".eumdac/tokens").is_file():
        raise PilotError("Run eumdac auth --interactive on the workstation first.")
    from eumdac.token import OAuth2Token

    token = OAuth2Token()
    os.umask(0o077)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with STATE.with_suffix(".lock").open("a") as lock, requests.Session() as client:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        client.trust_env = False

        def call(method, url, **kwargs):
            return request(client, token, method, url, **kwargs)

        def get(url, **kwargs):
            return call("GET", url, **kwargs)

        data = (
            json.loads(STATE.read_text())
            if STATE.exists()
            else dict(chain=CHAIN, ranges={}, jobs={})
        )
        if data["chain"] != CHAIN:
            raise PilotError("Checkpoint chain mismatch")
        for product in PRODUCTS:
            if product in data["ranges"]:
                continue
            result = {"native": ranges(get, product)}
            if product == PRODUCTS[0]:
                result["zip"] = ranges(get, product, native=False)
            data["ranges"][product] = result
            save(data)
            print(product, "native ranges", result["native"]["verified"], flush=True)
            time.sleep(1)
        for product in PRODUCTS[: args.limit]:
            measure(call, data, product)
        report(data)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        main()
    except PilotError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit(f"Pilot stopped ({type(exc).__name__}). Check local state.") from None
