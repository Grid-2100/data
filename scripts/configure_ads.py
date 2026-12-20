"""Prompt privately for an ADS token; do not overwrite working CDS credentials."""

import argparse
import getpass
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replace", action="store_true", help="Replace an existing Grid 2100 ADS credential"
    )
    args = parser.parse_args()
    directory = Path.home() / ".config/grid-2100"
    target = directory / "adsapirc"
    if target.exists() and not args.replace:
        raise SystemExit("ADS credentials already exist; use --replace to change them.")
    token = getpass.getpass("Paste your ADS personal access token (hidden): ").strip()
    if len(token) < 16 or any(c.isspace() for c in token):
        raise SystemExit("Expected a personal access token without whitespace; nothing saved.")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    partial = directory / ".adsapirc.new"
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(
            "url: https://ads.atmosphere.copernicus.eu/api\nkey: " + json.dumps(token) + "\n"
        )
        stream.flush()
        os.fsync(stream.fileno())
    partial.replace(target)
    print(f"Saved ADS credentials privately to {target}. Existing CDS configuration is unchanged.")


if __name__ == "__main__":
    main()
