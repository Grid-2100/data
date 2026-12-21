"""Fetch at most two one-hour ERA5 samples; never launches an archive download.

Persists request IDs to reuse queued jobs on restart, stops on errors, and avoids
submitting if another CDS request is active. Total file cap is 20 MiB per sample.
This is a diagnostic, not the eventual acquisition worker.
"""

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

logging.disable(logging.CRITICAL)


def main():
    from grid2100_data.copernicus import copernicus_client, job_id
    from grid2100_data.regions import DEFAULT
    from grid2100_data.storage import atomic_json

    plan = json.loads(Path("config/acquisition-plan.json").read_text())
    state_path = Path("scratch/cds-sample-state.json")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    client = copernicus_client()

    def save():
        atomic_json(state_path, state)

    for kind in ["single", "pressure"]:
        dataset = f"reanalysis-era5-{kind}-levels"
        entry = state.setdefault(kind, {})
        target = state_path.parent / f"cds-{kind}-2001-01-01T12.grib"
        request = {
            "product_type": ["reanalysis"],
            "variable": plan[f"era5_{kind}_level_variables"],
            "year": ["2001"],
            "month": ["01"],
            "day": ["01"],
            "time": ["12:00"],
            "area": DEFAULT.area("era5"),
            "data_format": "grib",
            "download_format": "unarchived",
        }
        if kind == "pressure":
            request["pressure_level"] = list(map(str, plan["pressure_levels_hpa"]))
        if entry.get("status") == "downloaded" and target.exists():
            saved = entry["request"]
            n, w, s, e = saved["area"]
            north, west, south, east = request["area"]
            if (
                n >= north
                and w <= west
                and s <= south
                and e >= east
                and dict(saved, area=request["area"]) == request
            ):
                continue
        if entry and entry.get("request") != request:
            raise SystemExit("Saved CDS sample selection differs")
        entry["request"] = request
        try:
            if "request_id" in entry:
                remote = client.get_remote(job_id(entry["request_id"]))
            else:
                active = client.get_jobs(limit=1, status=["accepted", "running"]).json
                if active.get("jobs"):
                    entry["status"] = "not_submitted_other_active_jobs"
                    save()
                    print(kind, entry["status"], flush=True)
                    return
                if entry.get("submitting_at"):
                    raise SystemExit("Inspect prior CDS sample submission before another request")
                process = client.get_process(dataset)
                entry["submitting_at"] = datetime.now(timezone.utc).isoformat()
                save()
                remote = process.submit(request)
                entry["request_id"] = job_id(remote.request_id)
                entry["submitted_at_utc"] = datetime.now(timezone.utc).isoformat()
                save()
            start = time.monotonic()
            while True:
                entry["status"] = remote.status
                save()
                print(kind, entry["status"], flush=True)
                if entry["status"] == "successful":
                    break
                if entry["status"] not in ["accepted", "running"] or time.monotonic() - start > 180:
                    return
                time.sleep(15)
            result = remote.get_results()
            received = 0
            start_download = time.monotonic()
            partial = target.with_suffix(".grib.partial")
            with requests.get(result.location, stream=True, timeout=(10, 30)) as response:
                response.raise_for_status()
                if int(response.headers.get("content-length", "0")) > 20 * 1024**2:
                    raise ValueError("Sample exceeded expected bound")
                with partial.open("wb") as out:
                    for chunk in response.iter_content(65536):
                        received += len(chunk)
                        if received > 20 * 1024**2:
                            raise ValueError("Sample exceeded expected bound")
                        out.write(chunk)
            # Verify every GRIB1/GRIB2 message framing, without requiring ecCodes.
            if received != result.content_length:
                raise ValueError("Unexpected CDS sample size")
            data = partial.read_bytes()
            pos, messages = 0, 0
            while pos < len(data):
                if data[pos : pos + 4] != b"GRIB":
                    raise ValueError("Non-GRIB response")
                edition = data[pos + 7]
                length = (
                    int.from_bytes(data[pos + 4 : pos + 7], "big")
                    if edition == 1
                    else int.from_bytes(data[pos + 8 : pos + 16], "big")
                )
                if (
                    edition not in [1, 2]
                    or length < 12
                    or data[pos + length - 4 : pos + length] != b"7777"
                ):
                    raise ValueError("Truncated GRIB message")
                pos += length
                messages += 1
            expected = len(request["variable"]) * len(request.get("pressure_level", [None]))
            if messages != expected:
                raise ValueError("Unexpected message count")
            partial.replace(target)
            entry.update(
                status="downloaded",
                bytes=received,
                messages=messages,
                download_seconds=round(time.monotonic() - start_download, 3),
                receipt_time_utc=datetime.now(timezone.utc).isoformat(),
                validation="GRIB framing/message count only; values not yet decoded",
            )
            save()
            print(kind, entry["bytes"], "bytes", messages, "messages", flush=True)
        except Exception as e:
            entry["error_type"] = type(e).__name__
            entry["http_status"] = getattr(getattr(e, "response", None), "status_code", None)
            save()
            print(kind, entry["error_type"], entry["http_status"], flush=True)
            return


if __name__ == "__main__":
    from _diagnostic import run_exclusive

    run_exclusive(main)
