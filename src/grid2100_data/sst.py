"""Conservative evidence for sparse SST chunks, independent of the ECMWF object store."""

import json
from datetime import datetime

import numcodecs
import numpy as np
import requests

from .http import TaskFailure, download

BASE = (
    "https://storage.googleapis.com/gcp-public-data-arco-era5/ar/full_37-1h-0p25deg-chunk-1.zarr-v3"
)
SAMPLES = (2001, 2006, 2012, 2020, 2025)


def reference_mask(guard):
    """One global hour in each historical time block. Never send CDS credentials."""
    sources = []
    with requests.Session() as client:
        client.trust_env = False

        def read(key):
            path = guard.path("raw/ecmwf/era5-sst-mask/" + key)
            receipt = download(
                BASE + "/" + key, path, guard=guard, session=client, max_bytes=6 * 1024**2
            )
            sources.append(dict(path=str(path.relative_to(guard.root)), receipt=receipt))
            return path.read_bytes()

        md = json.loads(read(".zmetadata"))["metadata"]

        def decode(name, key):
            spec = md[name + "/.zarray"]
            if spec["order"] != "C" or spec["filters"] or spec["compressor"]["id"] != "blosc":
                raise TaskFailure("Unexpected SST mask reference encoding")
            body = read(name + "/" + key)
            return np.frombuffer(
                numcodecs.get_codec(spec["compressor"]).decode(body), dtype=spec["dtype"]
            ).reshape(spec["chunks"])

        var = "sea_surface_temperature"
        if (
            md[var + "/.zarray"]["chunks"] != [1, 721, 1440]
            or md[var + "/.zarray"]["fill_value"] != "NaN"
            or md[var + "/.zattrs"]["_ARRAY_DIMENSIONS"] != ["time", "latitude", "longitude"]
            or md["time/.zattrs"]["units"] != "hours since 1900-01-01 00:00:00"
            or not np.array_equal(decode("latitude", "0"), np.arange(90, -90.1, -0.25))
            or not np.array_equal(decode("longitude", "0"), np.arange(0, 360, 0.25))
        ):
            raise TaskFailure("Unexpected SST mask reference grid")
        masked = np.ones((721, 1440), dtype=bool)
        width = md["time/.zarray"]["chunks"][0]
        origin = int(decode("time", "0")[0])
        for year in SAMPLES:
            hour = (datetime(year, 1, 1) - datetime(1900, 1, 1)).days * 24
            block, index = divmod(hour - origin, width)
            if decode("time", str(block))[index] != hour:
                raise TaskFailure("Unexpected SST mask reference hour")
            data = decode(var, f"{hour - origin}.0.0")[0]
            if not 0.3 < np.isfinite(data).mean() < 0.9 or np.isinf(data).any():
                raise TaskFailure("Unusable SST mask reference")
            # Convert from descending lat, 0..360 to ascending lat, -180..180.
            masked &= np.roll(np.isnan(data[::-1]), 720, axis=1)
    return masked, sources


def require_masked(mask, y, x):
    cells = mask[y * 4 : y * 4 + 4, x * 4 : x * 4 + 4]
    if cells.size == 0 or not cells.all():
        raise TaskFailure(f"Missing ARCO SST chunk overlaps expected data at {y}.{x}")
