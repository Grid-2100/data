"""Inspect metadata and small status/coordinate arrays; never read weather cubes.

Run outside the sandbox if asynchronous Icechunk reads stall there. Archives are
opened with readonly_session and Zarr mode='r'. Existing stores are never changed.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path

import icechunk
import numpy as np
import zarr


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    products = ["ICON-D2", "ICON-D2-EPS", "ICON-EU-EPS-13KM", "ICON-EU-EPS-10KM",
                "ICON-ART-EU-13KM", "ICON-ART-EU-10KM", "MOGREPS-UK", "MOGREPS-G"]
    report = {"inspected_at_utc": datetime.now(timezone.utc).isoformat(), "products": []}
    for name in products:
        repo = icechunk.Repository.open(icechunk.local_filesystem_storage(str(args.root/name)))
        session = repo.readonly_session("main")
        group = zarr.open_group(session.store, mode="r", use_consolidated=False)
        attrs = dict(group.attrs)
        item = {"product": name, "snapshot": session.snapshot_id, "attrs": attrs,
                "arrays": {k:{"shape":list(a.shape), "dtype":str(a.dtype), "attrs":dict(a.attrs)} for k,a in group.arrays()}}
        for k in ["init_time", "member", "ensemble_member", "step", "lead_time", "clat", "clon", "archived_at", "status"]:
            if k not in group:
                continue
            a = group[k]
            if a.ndim != 1 or a.nbytes > 8*1024**2:
                continue
            x = a[:]
            item[k] = {"min":str(x.min()), "max":str(x.max()), "count":len(x),
                       "attributes":dict(a.attrs), "first_values":[str(v) for v in x[:3]],
                       "last_values":[str(v) for v in x[-3:]]}
            if k == "status":
                item["status"]["counts"] = {str(k):v for k,v in Counter(x.tolist()).items()}
                active = np.flatnonzero(x > 0)
                if active.size:
                    item["status"]["first_last_nonzero_index"] = [int(active[0]), int(active[-1])]
                    times = group["init_time"][:]
                    item["status"]["first_last_nonzero_time_raw"] = [str(times[active[0]]),str(times[active[-1]])]
        report["products"].append(item)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"product":name, "crop_box":attrs.get("crop_box"),
                          "status":item.get("status"), "init_time":item.get("init_time"),
                          "members":item.get("member"), "licence":attrs.get("licence"),
                          "variables":list(attrs.get("variables",{}))}), flush=True)


if __name__ == "__main__":
    main()
