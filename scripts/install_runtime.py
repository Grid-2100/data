"""Install only Grid 2100's configuration/units; optionally enable approved work.

Run as jack, not root. No existing project, credential or service is modified.
"""

import argparse
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def install_file(source, target, mode):
    if target.is_symlink():
        raise SystemExit("Refusing to overwrite a symlink")
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(source.read_bytes())
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)


def main():
    from grid2100.storage import ArchiveGuard

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable", action="store_true")
    args = parser.parse_args()
    directory = Path.home() / ".config/grid-2100"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    config_path = directory / "storage.toml"
    if config_path.is_symlink():
        raise SystemExit("Refusing a symlinked Grid 2100 configuration")
    if not config_path.exists():
        install_file(ROOT / "config/production.example.toml", config_path, 0o600)
    config = tomllib.loads(config_path.read_text())
    guard = ArchiveGuard(config, create=True)
    Path(config["state_root"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    token_file = Path(config["credentials"]["hf_token_file"])
    if not token_file.exists():
        token = os.environ.get("HF_TOKEN")
        if not token:
            raise SystemExit("HF token unavailable; provide it securely before enabling PV")
        token_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(token + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    if token_file.stat().st_mode & 0o077:
        raise SystemExit("HF token file permissions must be 0600")
    units = Path.home() / ".config/systemd/user"
    units.mkdir(parents=True, exist_ok=True)
    for source in (ROOT / "systemd").glob("grid2100-*"):
        destination = units / source.name
        install_file(source, destination, 0o644)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    if args.enable:
        subprocess.run(
            [
                "systemctl",
                "--user",
                "enable",
                "--now",
                "grid2100-era5.timer",
                "grid2100-pv.timer",
                "grid2100-cams.timer",
            ],
            check=True,
        )
        subprocess.run(
            [
                "systemctl",
                "--user",
                "start",
                "grid2100-era5.service",
                "grid2100-pv.service",
                "grid2100-cams.service",
            ],
            check=True,
        )
    print(
        "Grid 2100 runtime installed"
        + (
            " and services started."
            if args.enable
            else "; services remain stopped until explicitly enabled."
        )
    )
    guard.close()


if __name__ == "__main__":
    main()
