"""Deterministic offline task planning, using the reviewed pinned source metadata."""

import json
from datetime import datetime, timezone

from . import RESOURCES
from .regions import region
from .weather import SPECS, epoch


def seed(state, config):
    manifest = json.loads(
        (RESOURCES / "docs/diagnostics/provider-probes-2026-12-20.json").read_text()
    )["huggingface"]
    if (
        manifest["sha"] != "02f17566e1b1a56dc8fd25cfabec67f065066e07"
        or not manifest["tree_matches_siblings"]
        or len({x["path"] for x in manifest["files"]}) != 263
        or sum(x["size"] for x in manifest["files"]) != 6249299834
    ):
        raise ValueError("Incomplete or unpinned UK PV manifest")
    for index, item in enumerate(manifest["files"]):
        payload = dict(
            revision=manifest["sha"],
            path=item["path"],
            size=item["size"],
            sha256=(item.get("lfs") or {}).get("oid"),
        )
        priority = (
            0 if item["path"] in ["metadata.csv", "bad_data.csv", "README.md"] else 100 + index
        )
        state.add("pv", "hf", priority, payload)
    crop = region(config)
    lat, lon = crop.axes("era5")
    metadata = json.loads(
        (RESOURCES / "docs/diagnostics/arco-pilot-metadata-2026-12-20.json").read_text()
    )["metadata"]
    arco = [name for name in SPECS["single"] if name + "/.zarray" in metadata]
    origin = epoch("1940-01-01T00:00:00Z")
    first = (epoch(config["era5"]["start"]) - origin) // (67584 * 3600)
    last = (epoch(config["era5"]["arco_end_exclusive"]) - 1 - origin) // (67584 * 3600)
    # Complete the useful recent spatial windows first, then work backwards.
    priority = 100
    for time_chunk in range(last, first - 1, -1):
        for variable in arco:
            for y in range(0, len(lat), 32):
                for x in range(0, len(lon), 32):
                    state.add(
                        "era5",
                        "arco",
                        priority,
                        dict(
                            region=crop.descriptor(),
                            variable=variable,
                            time_chunk=time_chunk,
                            latitude_indices=[y, min(y + 32, len(lat))],
                            longitude_indices=[x, min(x + 32, len(lon))],
                            source_metadata="arco-pilot-metadata-2026-12-20",
                        ),
                    )
                    priority += 1
    state.add(
        "era5",
        "cds",
        1,
        dict(
            region=crop.descriptor(),
            product="static",
            variables=[],
            start="2001-01-01T00:00:00Z",
            end_exclusive="2001-01-01T01:00:00Z",
            edition="static-reference",
        ),
    )
    stop = datetime.fromisoformat(config["era5"]["cds_end_exclusive"].replace("Z", "+00:00"))
    months = []
    for year in range(2001, stop.year + 1):
        for month in range(1, 13):
            start = datetime(year, month, 1, tzinfo=timezone.utc)
            end = datetime(year + int(month == 12), month % 12 + 1, 1, tzinfo=timezone.utc)
            if start >= stop:
                continue
            months.append((start, min(end, stop)))
    # Highest priority recent years, then older historical years. Every month is
    # retained in the queue, with pressure and single levels interleaved.
    for index, (start, end) in enumerate(reversed(months)):
        before_arco_end = end.timestamp() <= epoch(config["era5"]["arco_end_exclusive"])
        for offset, kind in enumerate(["single", "pressure"]):
            names = [
                n for n in SPECS[kind] if kind == "pressure" or not before_arco_end or n not in arco
            ]
            payload = dict(
                region=crop.descriptor(),
                product=kind,
                variables=names,
                start=start.isoformat().replace("+00:00", "Z"),
                end_exclusive=end.isoformat().replace("+00:00", "Z"),
                edition="initial-2026-12-20",
            )
            # Verify a real monthly request through each CDS conversion path
            # early, then let the efficient ARCO history run ahead of the rest.
            priority = (
                2 + offset if start.year == 2016 and start.month == 1 else 2000 + index * 2 + offset
            )
            state.add("era5", "cds", priority, payload)
    return state.counts()
