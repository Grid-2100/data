"""Bounded read-only provider checks. Never prints credentials or profile contents.

No dataset retrieval jobs, licence acceptance, publication, or bulk data downloads.
Public metadata and authenticated status checks only; each HTTP body is capped.
"""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import time

from ecmwf.datastores import Client
import requests
import yaml

logging.disable(logging.CRITICAL)
OUTPUT = Path("docs/diagnostics/provider-probes-2026-12-20.json")
report = {"checked_at_utc": datetime.now(timezone.utc).isoformat()}


def fetch(url, *, headers=None, method="GET", limit=8*1024**2):
    start = time.monotonic()
    with requests.request(method, url, headers=headers, timeout=(10, 30), stream=True,
                          allow_redirects=False) as r:
        info = {"http_status": r.status_code, "seconds": round(time.monotonic()-start, 3)}
        for k in ["content-length", "etag", "last-modified", "x-linked-size", "x-linked-etag"]:
            if k in r.headers:
                info[k] = r.headers[k]
        if method == "HEAD" or not r.ok or r.is_redirect:
            return info, None
        data = bytearray()
        for chunk in r.iter_content(65536):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("Diagnostic response exceeded size cap")
        info["response_bytes"] = len(data)
        return info, json.loads(data)


def run(name, fn):
    try:
        report[name] = fn()
    except Exception as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        report[name] = {"error_type": type(e).__name__, "http_status": status}
    print(name, json.dumps(report[name])[:2200], flush=True)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, indent=2) + "\n")


def hf():
    token = os.environ.get("HF_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    status, obj = fetch("https://huggingface.co/api/datasets/openclimatefix/uk_pv", headers=headers)
    result = {"metadata_request": status, "token_present": bool(token)}
    if token:
        result["token_check"], _ = fetch("https://huggingface.co/api/whoami-v2", headers=headers)
    if obj:
        result.update({k: obj.get(k) for k in ["sha", "gated", "private", "lastModified"]})
        result["licence"] = obj.get("cardData", {}).get("license")
        result["sibling_count"] = len(obj.get("siblings", []))
        result["metadata_file_access"], _ = fetch(
            f'https://huggingface.co/datasets/openclimatefix/uk_pv/resolve/{obj["sha"]}/metadata.csv',
            headers=headers, method="HEAD")
        tree_status, tree = fetch(f'https://huggingface.co/api/datasets/openclimatefix/uk_pv/tree/{obj["sha"]}?recursive=true&limit=1000', headers=headers)
        result["tree_request"] = tree_status
        if isinstance(tree, list):
            files = [x for x in tree if x.get("type") == "file"]
            result["files"] = [{k:x.get(k) for k in ["path", "size", "oid", "lfs"]} for x in files]
            result["listed_bytes"] = sum(x.get("size", 0) for x in files)
            result["tree_file_count"] = len(files)
            result["tree_matches_siblings"] = {x["path"] for x in files} == {x["rfilename"] for x in obj.get("siblings", [])}
    return result


def copernicus():
    path = Path.home()/".cdsapirc"
    config = yaml.safe_load(path.read_text()) if path.exists() else {}
    url = config.get("url", "")
    # Never send the credential to any host except its configured official CDS endpoint.
    if url != "https://cds.climate.copernicus.eu/api":
        return {"configured": bool(config), "current_cds_url": False, "authentication_tested": False}
    client = Client(url=url, key=config["key"], timeout=20, maximum_tries=1, sleep_max=1)
    client.check_authentication()
    licences = client.get_accepted_licences()
    safe_licences = [{k:v for k,v in x.items() if k in ["id", "revision", "title", "scope"]} for x in licences]
    return {"configured": True, "current_cds_url": True, "authentication_ok": True,
            "accepted_licences": safe_licences,
            "ads_config_present": (Path.home()/".adsapirc").exists(),
            "ads_tested": False}


def google():
    base = "https://storage.googleapis.com/gcp-public-data-arco-era5/ar/full_37-1h-0p25deg-chunk-1.zarr-v3"
    status, obj = fetch(base+"/.zmetadata")
    result = {"url": base, "request": status}
    if obj:
        md = obj["metadata"]
        result["attributes"] = md.get(".zattrs")
        result["arrays"] = {k[:-8]: {**v, "attributes": md.get(k[:-8]+"/.zattrs")} for k,v in md.items() if k.endswith("/.zarray")}
        result["sample_chunk_heads"] = {}
        for var in ["2m_temperature", "surface_solar_radiation_downwards", "temperature"]:
            a = md.get(var+"/.zarray")
            if a:
                # First hour of 2001 relative to 1940; index origin verified separately from coordinates.
                ix = int((datetime(2001,1,1)-datetime(1940,1,1)).total_seconds()/3600)
                key = ".".join(map(str, [ix]+[0]*(len(a["shape"])-1)))
                result["sample_chunk_heads"][var], _ = fetch(base+"/"+var+"/"+key, method="HEAD")
    return result


def stac(product):
    status, obj = fetch(f"https://stac.dynamical.org/{product}/collection.json")
    return {"request": status, "collection": obj}


if __name__ == "__main__":
    run("huggingface", hf)
    run("cds", copernicus)
    run("google_arco", google)
    for product in ["ecmwf-ifs-ens-forecast-15-day-0-25-degree", "ecmwf-ifs-ens-forecast-6-day-0-25-degree-virtual"]:
        run(product, lambda: stac(product))
    run("pvlive", lambda: {"request": fetch("https://api.pvlive.uk/pvlive/api/v4/gsp/0")[0]})
    run("elexon", lambda: {"request": fetch("https://data.elexon.co.uk/bmrs/api/v1/demand/outturn?from=2026-12-19T00%3A00%3A00Z&to=2026-12-19T01%3A00%3A00Z&format=json")[0]})
