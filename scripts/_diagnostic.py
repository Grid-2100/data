"""Coordinate manual, bounded provider probes with running Grid 2100 workers."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def run_exclusive(main):
    from types import SimpleNamespace

    import requests

    from grid2100.providers import Deferred, account_idle, check_outstanding, provider_slot
    from grid2100.state import State
    from grid2100.storage import load_config

    config = load_config()
    try:
        state = State(config["state_root"])
        with provider_slot(state, "copernicus", SimpleNamespace(check=lambda: None)):
            check_outstanding(state, {"id": "diagnostic"})
            account_idle(config)
            main()
    except (BlockingIOError, Deferred):
        raise SystemExit("Another Copernicus request is active. No probe submitted.") from None
    except requests.RequestException as exc:
        status = getattr(exc.response, "status_code", None)
        raise SystemExit(f"Provider probe failed ({type(exc).__name__}, HTTP {status})") from None
    except Exception as exc:
        raise SystemExit(f"Probe failed ({type(exc).__name__})") from None
