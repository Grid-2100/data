"""Compare one fixed day of Google ARCO with our unrounded CDS GB snapshot. No archive writes."""

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime

import numcodecs
import numpy as np
import requests

from grid2100_data import RESOURCES
from grid2100_data.reader import Era5Reader
from grid2100_data.storage import ArchiveGuard, load_config
from grid2100_data.weather import SPECS

BASE = "https://storage.googleapis.com/gcp-public-data-arco-era5/ar/full_37-1h-0p25deg-chunk-1.zarr-v3/"
START = "2016-01-15"
END = "2016-01-16"
SNAPSHOT = "22S2ADSCQ211WCWTWXEG"
local = threading.local()


def fetch(key):
    if not hasattr(local, "client"):
        local.client = requests.Session()
        local.client.trust_env = False
    with local.client.get(BASE + key, timeout=(10, 40), stream=True, allow_redirects=False) as r:
        if r.status_code != 200:
            raise RuntimeError(f"Unexpected status {r.status_code} for {key}")
        body = r.raw.read((6 << 20) + 1, decode_content=True)
        if len(body) > 6 << 20:
            raise ValueError("Oversized object")
        return body


def array(meta, name, index):
    spec = meta[name + "/.zarray"]
    if spec["filters"] or spec["order"] != "C" or spec["compressor"]["id"] != "blosc":
        raise ValueError("Unexpected Google encoding")
    chunk = fetch(name + "/" + index)
    data = numcodecs.get_codec(spec["compressor"]).decode(chunk)
    return np.frombuffer(data, dtype=spec["dtype"]).reshape(spec["chunks"]), len(chunk)


def positions(source, target):
    match = target[:, None] == source[None, :]
    if not np.all(match.sum(axis=1) == 1):
        raise ValueError("Coordinates disagree")
    return match.argmax(axis=1)


def compare(a, b):
    common = np.isfinite(a) & np.isfinite(b)
    if not common.any():
        raise ValueError("No common finite data")
    diff = np.abs(a[common].astype(float) - b[common])
    return dict(
        compared=int(diff.size),
        missing_mask_changes=int(np.count_nonzero(np.isnan(a) != np.isnan(b))),
        changed=int(np.count_nonzero(diff)),
        max_absolute_error=float(diff.max()),
        mean_absolute_error=float(diff.mean()),
    )


def pilot(guard):
    source = Era5Reader(
        guard.path("standardised/era5/gb_large/single-levels.icechunk"), snapshot_id=SNAPSHOT
    )
    saved = json.loads(
        (RESOURCES / "docs/diagnostics/arco-pilot-metadata-2026-12-20.json").read_text()
    )["metadata"]
    names = {k: v["name"] for k, v in SPECS["single"].items() if k + "/.zarray" not in saved}
    if len(names) != 15:
        raise ValueError("Expected 15 additional fields")
    windows = {k: source.read_window(k, START, END) for k in names}
    sample = next(iter(windows.values()))
    metadata = fetch(".zmetadata")
    meta = json.loads(metadata)["metadata"]
    lat = positions(array(meta, "latitude", "0")[0], sample["latitude"])
    lon = positions(array(meta, "longitude", "0")[0] % 360, sample["longitude"] % 360)
    hour = int((np.datetime64(START) - np.datetime64("1900-01-01")) / np.timedelta64(1, "h"))
    block, offset = divmod(hour, meta["time/.zarray"]["chunks"][0])
    times = array(meta, "time", str(block))[0][offset : offset + 24]
    if meta["time/.zattrs"]["units"] != "hours since 1900-01-01 00:00:00" or not np.array_equal(
        times * 3600 - 2208988800, sample["time"]
    ):
        raise ValueError("Time axis disagrees")
    for name in names.values():
        if meta[name + "/.zarray"]["chunks"] != [1, 721, 1440] or meta[name + "/.zattrs"][
            "_ARRAY_DIMENSIONS"
        ] != ["time", "latitude", "longitude"]:
            raise ValueError("Unexpected field dimensions")

    def region(pair):
        key, h = pair
        data, nbytes = array(meta, names[key], f"{hour + h}.0.0")
        return key, h, data[0][np.ix_(lat, lon)], nbytes

    crop = {k: np.empty_like(w["values"]) for k, w in windows.items()}
    sizes = dict.fromkeys(names, 0)
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=4) as pool:
        for key, h, data, nbytes in pool.map(region, [(k, h) for h in range(24) for k in names]):
            crop[key][h] = data
            sizes[key] += nbytes
    elapsed = time.monotonic() - start
    fields = {}
    for k, w in windows.items():
        fields[k] = dict(
            name=names[k],
            google_units=meta[names[k] + "/.zattrs"]["units"],
            cds_units=w["units"],
            bytes=sizes[k],
            **compare(crop[k], w["values"]),
        )
    guard.check()
    return dict(
        completed_at=datetime.now(UTC).isoformat(),
        source=BASE,
        metadata_sha256=hashlib.sha256(metadata).hexdigest(),
        cds_snapshot=SNAPSHOT,
        region="gb_large",
        start_utc=START,
        end_exclusive_utc=END,
        workers=4,
        field_requests=360,
        field_bytes=sum(sizes.values()),
        field_seconds=round(elapsed, 3),
        fields=fields,
    )


if __name__ == "__main__":
    with closing(ArchiveGuard(load_config())) as guard:
        print(json.dumps(pilot(guard), indent=2))
