"""Opt-in, one-shot EUMETView trial. Local operational state only."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .storage import atomic_json, file_lock, load_config

NAME = "eumetview-trial.json"


def start(root):
    """Never extend an existing window, even on repeated invocation or reboot."""
    path = root / NAME
    with file_lock(root / "locks/eumetview.lock", blocking=False):
        if path.exists():
            raise SystemExit("A trial record already exists. Use status to inspect it.")
        now = datetime.now(UTC)
        atomic_json(
            path,
            dict(
                started_at=now.isoformat(),
                ends_at=(now + timedelta(days=1)).isoformat(),
                requests=0,
                overlaps=0,
                peak=0,
                min_spacing_s=None,
                http={},
                images=0,
                gaps=0,
                jpeg_bytes=0,
                errors=0,
                batches=0,
            ),
        )


class Trial:
    """Counters cover the trial window only, including any serial fallback."""

    def __init__(self, root):
        self.path = root / NAME
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.start = self.end = 0
        if self.data:
            self.start = datetime.fromisoformat(self.data["started_at"]).timestamp()
            self.end = datetime.fromisoformat(self.data["ends_at"]).timestamp()

    def active(self, now):
        return self.start <= now < self.end

    def parallel(self, now):
        return (
            self.active(now)
            and "fallback_at" not in self.data
            and now >= self.data.get("serial_until", 0)
        )

    def save(self):
        atomic_json(self.path, self.data)

    def report(self, now):
        if not self.data:
            return {"mode": "serial"}
        elapsed = max(0, min(now, self.end) - self.start)
        return dict(
            self.data,
            mode="parallel" if self.parallel(now) else "serial",
            elapsed_hours=round(elapsed / 3600, 3),
            images_per_hour=round(self.data["images"] * 3600 / elapsed, 1) if elapsed else None,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "status"))
    args = parser.parse_args()
    root = Path(load_config()["state_root"])
    if args.action == "start":
        start(root)
    print(json.dumps(Trial(root).report(datetime.now(UTC).timestamp()), indent=2))


if __name__ == "__main__":
    main()
