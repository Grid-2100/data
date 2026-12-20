"""Bounded ECMWF spatial ARCO pilot against the previously retrieved CDS hour."""

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import eccodes as ec
import numcodecs
import numpy as np
import requests
import yaml

BASE = "https://arco.datastores.ecmwf.int/cadl-arco-geo-002/arco/reanalysis_era5_single_levels/sfc/geoChunked.zarr"


def main():
    logging.disable(logging.CRITICAL)
    cfg = yaml.safe_load((Path.home() / ".cdsapirc").read_text())
    assert cfg["url"] == "https://cds.climate.copernicus.eu/api"
    session = requests.Session()
    session.headers["Authorization"] = "Bearer " + cfg["key"]
    output = Path("scratch/arco-pilot")
    output.mkdir(parents=True, exist_ok=True)
    receipts = []

    def get(key):
        start = time.monotonic()
        with session.get(
            BASE + "/" + key, stream=True, timeout=(10, 60), allow_redirects=False
        ) as r:
            r.raise_for_status()
            assert not r.is_redirect
            body = bytearray()
            for chunk in r.iter_content(65536):
                body.extend(chunk)
                if len(body) > 16 * 1024**2:
                    raise ValueError("Pilot object exceeded 16 MiB cap")
            receipts.append(
                dict(
                    key=key,
                    bytes=len(body),
                    seconds=round(time.monotonic() - start, 3),
                    etag=r.headers.get("etag"),
                    received_at=datetime.now(timezone.utc).isoformat(),
                )
            )
        (output / key.replace("/", "__")).write_bytes(body)
        return bytes(body)

    md = json.loads(get(".zmetadata"))["metadata"]

    def decode(name, key):
        m = md[name + "/.zarray"]
        assert m["filters"] is None and m["order"] == "C"
        return np.frombuffer(
            numcodecs.get_codec(m["compressor"]).decode(get(name + "/" + key)), dtype=m["dtype"]
        )

    lat = decode("latitude", "0")
    lon = decode("longitude", "0")
    origin = int(decode("time", "0")[0])
    valid = int(datetime(2001, 1, 1, 12, tzinfo=timezone.utc).timestamp())
    index = (valid - origin) // 3600
    time_chunk = md["time/.zarray"]["chunks"][0]
    actual_time = decode("time", str(index // time_chunk))[index % time_chunk]
    assert actual_time == valid
    lat_index = int(np.flatnonzero(np.isclose(lat, 55))[0])
    lon_index = int(np.flatnonzero(np.isclose((lon + 180) % 360 - 180, -2))[0])
    reference = {}
    with Path("scratch/cds-single-2001-01-01T12.grib").open("rb") as stream:
        while (gid := ec.codes_grib_new_from_file(stream)) is not None:
            try:
                name = ec.codes_get(gid, "shortName")
                if name in ["2t", "ssrd", "tp"]:
                    point = ec.codes_grib_find_nearest(gid, 55, -2)[0]
                    reference[name] = float(point["value"])
            finally:
                ec.codes_release(gid)
    comparisons = []
    for name, short, tolerance in [("t2m", "2t", 0.02), ("ssrd", "ssrd", 10.0), ("tp", "tp", 1e-6)]:
        chunks = md[name + "/.zarray"]["chunks"]
        coords = [index, lat_index, lon_index]
        key = ".".join(str(v // n) for v, n in zip(coords, chunks))
        data = decode(name, key).reshape(chunks)
        value = float(data[tuple(v % n for v, n in zip(coords, chunks))])
        difference = value - reference[short]
        comparisons.append(
            dict(
                variable=name,
                latitude=55,
                longitude=-2,
                valid_time="2001-01-01T12:00:00Z",
                arco=value,
                cds=reference[short],
                difference=difference,
                tolerance=tolerance,
                passed=abs(difference) <= tolerance,
                source_chunks=chunks,
                decoded_bytes=data.nbytes,
                finite_fraction=float(np.isfinite(data).mean()),
            )
        )
    report = dict(
        checked_at=datetime.now(timezone.utc).isoformat(),
        source=BASE,
        coordinate_bounds=dict(
            latitude=[float(lat.min()), float(lat.max())],
            longitude=[float(lon.min()), float(lon.max())],
        ),
        time_origin_utc=datetime.fromtimestamp(origin, timezone.utc).isoformat(),
        receipts=receipts,
        comparisons=comparisons,
        passed=all(x["passed"] for x in comparisons),
    )
    Path("docs/diagnostics/arco-pilot-2026-12-20.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(json.dumps(report, indent=2))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
