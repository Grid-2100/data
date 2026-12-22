"""Two fixed days of EUMETView map imagery. Run with an isolated uv --with pillow overlay."""

import hashlib
import io
import json
import math
import os
import re
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from grid2100_data.state import State, utcnow
from grid2100_data.storage import (
    ArchiveGuard,
    atomic_json,
    file_lock,
    fsync_directory,
    load_config,
    reserve_space,
    restrict_writes,
)

URL = "https://view.eumetsat.int/geoserver/ows"
LANE = "pilot-eumetview"
BASE = Path("eumetsat/eumetview/gb_large/pilot-2026-12-22")
LIMIT = 1 << 20


def plan():
    # Fixed UTC display windows for comparison, not estimates of local sunrise.
    for day, start, end in [("2025-01-24", 9, 16), ("2025-06-21", 5, 20)]:
        for hour in [12, *range(12), *range(13, 24)]:
            layer = "msg_fes:rgb_eview" if start <= hour < end else "msg_fes:ir108"
            for minute in range(0, 60, 15):
                yield layer, f"{day}T{hour:02}:{minute:02}:00Z"
            yield "mtg_fd:rgb_geocolour", f"{day}T{hour:02}:00:00Z"
            if hour == 12:
                for minute in range(0, 30, 5):
                    yield "msg_rss:rgb_natural_nrt", f"{day}T12:{minute:02}:00Z"


def map_parameters(bounds):
    north, west, south, east = bounds

    def project(lon, lat):
        return 6378137 * math.radians(lon), 6378137 * math.asinh(math.tan(math.radians(lat)))

    a, b = project(west, south)
    c, d = project(east, north)
    return dict(
        SERVICE="WMS",
        VERSION="1.3.0",
        REQUEST="GetMap",
        CRS="EPSG:3857",
        BBOX=f"{a},{b},{c},{d}",
        WIDTH=900,
        HEIGHT=round(900 * (d - b) / (c - a)),
        FORMAT="image/jpeg",
        STYLES="",
    )


def validate(body, params, warning):
    from PIL import Image

    selected = re.fullmatch(r"99 Nearest value used: time=(\S+) ISO8601 \(([^)]+)\)", warning)
    if (
        not selected
        or selected[2] != params["LAYERS"]
        or (datetime.fromisoformat(selected[1]) != datetime.fromisoformat(params["TIME"]))
    ):
        raise ValueError(f"unconfirmed or substituted map time {warning[:120]}")
    with Image.open(io.BytesIO(body), formats=["JPEG"]) as image:
        if image.size != (params["WIDTH"], params["HEIGHT"]):
            raise ValueError("unexpected map size")
        image.load()
        lo, hi = image.convert("L").getextrema()
        if hi - lo < 5:
            raise ValueError("nearly uniform image")
    return selected[1]


def capture(guard, session, params):
    from grid2100_data.http import TransientFailure, digest_file, retry_seconds

    layer = params["LAYERS"]
    stamp = params["TIME"]
    stem = BASE / stamp[:10] / f"{stamp[11:16].replace(':', '')}-{layer.replace(':', '-')}"
    target = guard.path("raw" / stem.with_suffix(".jpg"))
    receipt = guard.path("manifests" / stem.with_suffix(".json"))
    if receipt.exists():
        saved = json.loads(receipt.read_text())
        if saved["params"] != params or digest_file(target) != saved["sha256"]:
            raise RuntimeError("pilot replay mismatch")
        return
    if target.exists():
        raise RuntimeError("inspect unreceipted JPEG before continuing")
    guard.check(reserve=LIMIT)
    started = time.monotonic()
    with session.get(URL, params=params, timeout=(10, 35), stream=True, allow_redirects=False) as r:
        if r.status_code == 429 or r.status_code >= 500:
            raise TransientFailure(
                str(r.status_code), retry_seconds(r.headers.get("Retry-After", "3"))
            )
        if r.status_code == 200 and r.headers.get("Content-Type", "").startswith("text/xml"):
            reason = r.raw.read(2048, decode_content=True).decode("utf8", "replace")
            raise ValueError(
                "WMS exception " + " ".join(re.sub("<[^>]*>", "", reason).split())[:200]
            )
        if r.status_code != 200 or r.headers.get("Content-Type") != "image/jpeg":
            raise RuntimeError(
                f"unexpected response {r.status_code} {r.headers.get('Content-Type')}"
            )
        body = r.raw.read(LIMIT + 1, decode_content=True)
        received = utcnow()
        if len(body) > LIMIT:
            raise RuntimeError("oversized map")
        warning = r.headers.get("Warning", "")
        selected = validate(body, params, warning)
        meta = dict(
            url=URL,
            params=params,
            selected_map_time=selected,
            warning=warning,
            received_at=received,
            observation_time=None,
            provider_published_at=None,
            forecast_reference_time=None,
            elapsed_seconds=round(time.monotonic() - started, 3),
            cache_control=r.headers.get("Cache-Control"),
            bytes=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
            path=str(target.relative_to(guard.root)),
            source="EUMETSAT Meteosat",
            dataset="eumetview-gb-large",
        )
    guard.check(reserve=LIMIT)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    with partial.open("wb") as f:
        f.write(body)
        f.flush()
        os.fsync(f.fileno())
    os.replace(partial, target)
    fsync_directory(target.parent)
    atomic_json(receipt, meta)
    print(stamp, layer, len(body), flush=True)
    time.sleep(max(0, 0.5 - (time.monotonic() - started)))


def main():
    config = load_config()
    root = Path(config["state_root"])
    os.umask(0o027)
    with closing(ArchiveGuard(config)) as guard:
        restrict_writes([guard.fd, root])
        import requests
        import urllib3

        from grid2100_data.http import TransientFailure
        from grid2100_data.regions import DEFAULT, region

        if region(config) != DEFAULT:
            raise SystemExit("This pilot is limited to gb_large")
        common = map_parameters(DEFAULT.bounds)
        with file_lock(root / f"locks/{LANE}.lock", blocking=False), requests.Session() as client:
            client.trust_env = False
            client.headers["User-Agent"] = "Grid2100/1 (historical GB map pilot)"
            state = State(root)
            reserve_space(state, guard, LANE, 300 << 20)
            try:
                for layer, stamp in plan():
                    for attempt in range(3):
                        try:
                            capture(guard, client, dict(common, LAYERS=layer, TIME=stamp))
                            break
                        except ValueError as exc:
                            print("REJECTED", layer, stamp, exc, flush=True)
                            time.sleep(1)
                            break
                        except (
                            TransientFailure,
                            requests.RequestException,
                            urllib3.exceptions.HTTPError,
                        ) as exc:
                            if attempt == 2:
                                raise
                            time.sleep(max(3 ** (attempt + 1), getattr(exc, "retry_after", 0)))
            finally:
                with state.db:
                    state.db.execute("DELETE FROM reservations WHERE lane=?", (LANE,))


if __name__ == "__main__":
    main()
