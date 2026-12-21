"""Bounded provider work loop, imported only after filesystem confinement."""

import errno
import json
import logging
import random
import time
import traceback
from pathlib import Path

import requests
import zarr

from .http import ObjectTransferFailure, PermanentFailure, TaskFailure, TransientFailure
from .providers import Deferred, acquire_arco, acquire_cds, acquire_pv
from .regions import region
from .state import State, canonical, utcnow
from .storage import (
    ArchiveSyncError,
    BudgetExceeded,
    StorageUnavailable,
    atomic_json,
    file_lock,
    reserve_space,
)


def run(config, guard, lane, max_tasks=None):
    logging.disable(logging.CRITICAL)
    zarr.config.set({"async.concurrency": 4, "threading.max_workers": 4})
    state = State(config["state_root"])
    with file_lock(state.root / f"locks/{lane}.lock", blocking=False):
        state.recover(lane)
        health = dict(
            lane=lane,
            started_at=utcnow(),
            phase="starting",
            write_confinement="Landlock",
            completed_this_run=0,
        )
        health_path = state.root / f"health-{lane}.json"
        last_print = 0

        def heartbeat(detail=None):
            nonlocal last_print
            health.update(updated_at=utcnow(), detail=detail)
            atomic_json(health_path, health)
            if time.monotonic() - last_print > 60:
                print(json.dumps(health), flush=True)
                last_print = time.monotonic()

        if state.db.execute(
            "SELECT COUNT(*) FROM tasks WHERE lane=? AND status='blocked'", (lane,)
        ).fetchone()[0]:
            health["phase"] = "blocked"
            heartbeat("Use status and retry after resolving the recorded error")
            return
        completed = 0
        while max_tasks is None or completed < max_tasks:
            task = state.next(lane)
            if task is None:
                counts = state.counts(lane)
                phase = (
                    "incomplete"
                    if any(r["status"] not in ("done", "superseded") for r in counts)
                    else "idle"
                )
                health.update(phase=phase, counts=counts)
                heartbeat()
                return
            health.update(
                phase="acquiring", task_id=task["id"], kind=task["kind"], selection=task["payload"]
            )
            heartbeat()
            state.update(task["id"], status="running", error=None)
            try:
                guard.check()
                if (
                    lane in ("era5", "cams")
                    and task["payload"].get("region") != region(config).descriptor()
                ):
                    raise PermanentFailure(
                        "Queue region differs from config. Review outstanding work before switching regions."
                    )
                # Covers raw bytes, decoded monthly buffers, new Icechunk chunks,
                # metadata and a conservative allowance for failed writes.
                reserve = {"era5": 5 * 1024**3, "pv": 512 * 1024**2, "cams": 4 * 1024**3}[lane]
                used = reserve_space(state, guard, lane, reserve)
                health["archive_bytes_at_task_start"] = used
                state.event(task["id"], "started")
                if task["kind"] in ("ads", "ads_tile"):
                    from .cams import acquire_cams

                    function = acquire_cams
                else:
                    function = {"hf": acquire_pv, "arco": acquire_arco, "cds": acquire_cds}[
                        task["kind"]
                    ]
                result = function(task, state, guard, config, heartbeat)
                state.update(task["id"], status="done", result=canonical(result), error=None)
                state.event(task["id"], "completed", result)
                completed += 1
                health.update(
                    completed_this_run=completed, last_completed_at=utcnow(), last_result=result
                )
                print(
                    json.dumps(dict(event="completed", lane=lane, task_id=task["id"], **result)),
                    flush=True,
                )
            except Deferred as exc:
                state.update(
                    task["id"], status="pending", next_attempt=time.time() + 300, error=str(exc)
                )
                health["phase"] = "waiting_for_provider"
                heartbeat(str(exc))
                return
            except (StorageUnavailable, BudgetExceeded) as exc:
                state.update(task["id"], status="pending", error=str(exc))
                health["phase"] = "storage_paused"
                heartbeat(str(exc))
                return
            except Exception as exc:
                if isinstance(exc, OSError) and exc.errno in {
                    errno.ENOSPC,
                    errno.EIO,
                    errno.EROFS,
                    errno.ENODEV,
                    errno.ESTALE,
                    errno.EDQUOT,
                }:
                    reason = f"Storage I/O error {exc.errno}"
                    # A subsequent sync can succeed after a write-back error has
                    # been reported once. Check the retained source before retry.
                    if isinstance(exc, ArchiveSyncError) and exc.errno == errno.EIO:
                        reason = "Archive syncfs EIO. Verify snapshot against source before retry."
                        state.update(task["id"], status="blocked", error=reason)
                        state.event(task["id"], "blocked", dict(reason=reason))
                        health["phase"] = "blocked"
                        heartbeat(reason)
                        return
                    state.update(task["id"], status="pending", error=reason)
                    health["phase"] = "storage_paused"
                    heartbeat(reason)
                    return
                attempts = task["attempts"] + 1
                status = getattr(getattr(exc, "response", None), "status_code", None)
                transient = isinstance(
                    exc,
                    (
                        TransientFailure,
                        requests.ConnectionError,
                        requests.Timeout,
                        requests.exceptions.ChunkedEncodingError,
                    ),
                ) or (status is not None and (status in (408, 429) or status >= 500))
                if isinstance(exc, (PermanentFailure, TransientFailure)):
                    reason = str(exc)
                else:
                    frame = traceback.extract_tb(exc.__traceback__)[-1]
                    reason = f"{type(exc).__name__} at {Path(frame.filename).name}:{frame.lineno}; HTTP status {status}"
                retry = transient and attempts < config["acquisition"]["max_transient_attempts"]
                delay = max(
                    min(3600, 30 * 2 ** (attempts - 1)) + random.uniform(0, 15),
                    getattr(exc, "retry_after", 0),
                )
                isolated = isinstance(exc, TaskFailure) or (
                    not retry and isinstance(exc, ObjectTransferFailure)
                )
                outcome = "pending" if retry else "quarantined" if isolated else "blocked"
                state.update(
                    task["id"],
                    status=outcome,
                    attempts=attempts,
                    next_attempt=time.time() + delay,
                    error=reason,
                )
                state.event(
                    task["id"],
                    "retry_scheduled" if retry else outcome,
                    dict(reason=reason, attempts=attempts),
                )
                health.update(phase="retry_wait" if retry else outcome, error=reason)
                heartbeat()
                if isolated:
                    print(
                        json.dumps(
                            dict(event=outcome, lane=lane, task_id=task["id"], error=reason)
                        ),
                        flush=True,
                    )
                    continue
                return
            finally:
                state.db.execute("DELETE FROM reservations WHERE lane=?", (lane,))
                state.db.commit()
        health.update(phase="batch_complete", counts=state.counts(lane))
        heartbeat()
