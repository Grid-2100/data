"""One bounded June-2025 CAMS gridded request around Shetland; no backfill."""

import json
import logging
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import requests
import yaml
from ecmwf.datastores import Client


def main():
    logging.disable(logging.CRITICAL)
    candidates = [
        Path.home() / ".config/grid-2100/adsapirc",
        Path.home() / ".adsapirc",
        Path.home() / ".cdsapirc",
    ]
    credential = next(p for p in candidates if p.exists())
    cfg = yaml.safe_load(credential.read_text())
    client = Client(
        url="https://ads.atmosphere.copernicus.eu/api",
        key=cfg["key"],
        timeout=30,
        maximum_tries=1,
        sleep_max=1,
    )
    root = Path("scratch/cams-pilot")
    root.mkdir(parents=True, exist_ok=True)
    state_path = root / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    request = dict(
        variable=[
            "global_horizontal_irradiation",
            "direct_horizontal_irradiation",
            "diffuse_horizontal_irradiation",
            "direct_normal_irradiation",
        ],
        sky_type=["clear", "observed_cloud"],
        version=["4.6_rev2"],
        year=["2025"],
        month=["06"],
        area=[61.2, -2.2, 59.8, -0.6],
    )

    def save():
        state_path.write_text(json.dumps(state, indent=2) + "\n")
        Path("docs/diagnostics/cams-pilot-2026-12-20.json").write_text(
            json.dumps(state, indent=2) + "\n"
        )

    if "request_id" not in state:
        if client.get_jobs(limit=1, status=["accepted", "running"]).json.get("jobs"):
            raise SystemExit("Another ADS job is active; pilot was not submitted.")
        state.update(request=request, submitted_at=datetime.now(timezone.utc).isoformat())
        save()
        remote = client.get_process("cams-gridded-solar-radiation").submit(request)
        state["request_id"] = remote.request_id
        save()
    else:
        remote = client.get_remote(state["request_id"])
    deadline = time.monotonic() + 300
    while True:
        state["status"] = remote.status
        save()
        print("CAMS pilot", state["status"], flush=True)
        if state["status"] == "successful":
            break
        if state["status"] not in ["accepted", "running"] or time.monotonic() > deadline:
            return
        time.sleep(15)
    target = root / "provider-response.bin"
    if not target.exists():
        location = remote.get_results().location
        n = 0
        partial = target.with_suffix(".part")
        with requests.get(location, stream=True, timeout=(10, 60)) as response:
            response.raise_for_status()
            with partial.open("wb") as stream:
                for chunk in response.iter_content(65536):
                    n += len(chunk)
                    if n > 128 * 1024**2:
                        raise ValueError("CAMS pilot exceeded 128 MiB transfer cap")
                    stream.write(chunk)
        partial.replace(target)
        state.update(bytes=n, received_at=datetime.now(timezone.utc).isoformat())
        save()
    if zipfile.is_zipfile(target):
        with zipfile.ZipFile(target) as archive:
            if sum(x.file_size for x in archive.infolist()) > 256 * 1024**2:
                raise ValueError("CAMS extraction too large")
            files = []
            for item in archive.infolist():
                path = Path(item.filename)
                if path.is_absolute() or ".." in path.parts:
                    raise ValueError("Unsafe archive path")
                archive.extract(item, root / "files")
                files.append(item.filename)
            state["files"] = files
    else:
        state["files"] = [target.name]
    save()
    print(json.dumps(state, indent=2))


if __name__ == "__main__":
    main()
