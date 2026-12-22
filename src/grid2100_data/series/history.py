"""Fixed price history through the last complete day. Independent of live polling."""

import time
from datetime import UTC, date, datetime, timedelta

from ..power.common import session
from ..state import canonical, utcnow
from ..storage import BudgetExceeded, StorageUnavailable, atomic_json
from .archive import error_text, read
from .prices import AGILE, REGIONS, market, tariff

LANE = "series-history"
# First request month per product. A rate can outlive the sign-up window.
FIRST_MONTH = {
    AGILE: "2024-09-01",
    "AGILE-24-04-03": "2024-03-01",
    "AGILE-23-12-06": "2023-12-01",
    "AGILE-FLEX-22-11-25": "2022-11-01",
    "AGILE-22-08-31": "2022-08-01",
    "AGILE-22-07-22": "2022-07-01",
    "AGILE-18-02-21": "2017-01-01",
}


def jobs(cutoff):
    # Interleave providers. Probe earliest and recent data before filling the middle.
    for kind, first, width in (
        ("elexon-system-prices", "2015-11-06", 1),
        ("elexon-mid", "2016-09-12", 7),
    ):
        start = date.fromisoformat(first)
        while start < cutoff:
            days = min(width, (cutoff - start).days)
            yield (
                kind,
                0 if str(start) == first else (cutoff - start).days,
                dict(day=str(start), days=days),
            )
            start += timedelta(days=days)
    for product, first in FIRST_MONTH.items():
        start = date.fromisoformat(first)
        while start < cutoff:
            end = min(cutoff, (start.replace(day=28) + timedelta(days=4)).replace(day=1))
            for region in REGIONS:
                priority = 0 if region == "A" and str(start) == first else (cutoff - end).days + 1
                yield (
                    "octopus-agile-import",
                    priority,
                    dict(start=str(start), end=str(end), product=product, area=region),
                )
            start = end


def seed(guard, state):
    path = guard.path("manifests/electricity/history/price-plan.json")
    if not path.exists():
        atomic_json(
            path, dict(cutoff_exclusive=str(datetime.now(UTC).date()), products=FIRST_MONTH)
        )
    plan = read(path)
    marker = state.root / "series-history-seeded.json"
    if not marker.exists():
        count = 0
        for kind, priority, spec in jobs(date.fromisoformat(plan["cutoff_exclusive"])):
            state.add(LANE, kind, priority, spec)
            count += 1
        atomic_json(marker, dict(**plan, tasks=count))


def perform(client, guard, state, task, snapshot):
    spec = task["payload"]
    if task["kind"] == "octopus-agile-import":
        return tariff(
            client,
            guard,
            state,
            spec["product"],
            spec["area"],
            datetime.fromisoformat(spec["start"]).replace(tzinfo=UTC),
            datetime.fromisoformat(spec["end"]).replace(tzinfo=UTC),
            snapshot=snapshot,
        )
    return market(
        client,
        guard,
        state,
        task["kind"],
        date.fromisoformat(spec["day"]),
        spec["days"],
        snapshot=snapshot,
    )


def run(guard, state):
    seed(guard, state)
    snapshot = read(state.root / "series-history-seeded.json")["cutoff_exclusive"]
    start = time.monotonic()
    health = state.root / "health-series-history.json"
    with session() as client:
        for i in range(120):
            task = state.next(LANE)
            if task is None or time.monotonic() - start > 1200:
                break
            ident = task["id"]
            provider = "octopus" if task["kind"] == "octopus-agile-import" else "elexon"
            delay = state.remaining(provider)
            if delay:
                with state.db:
                    state.db.execute(
                        "UPDATE tasks SET next_attempt=? WHERE lane=? AND status='pending' AND kind=? AND next_attempt<?",
                        (time.time() + delay, LANE, task["kind"], time.time() + delay),
                    )
                continue
            guard.check()
            state.update(ident, status="running")
            try:
                receipt = perform(client, guard, state, task, snapshot)
            except (StorageUnavailable, BudgetExceeded):
                raise
            except Exception as exc:
                guard.check()
                attempt = task["attempts"] + 1
                error = error_text(exc)
                print(task["kind"], task["payload"], error, flush=True)
                state.update(
                    ident,
                    status="blocked" if attempt >= 5 else "pending",
                    error=error,
                    attempts=attempt,
                    next_attempt=time.time()
                    + max(60 * 2 ** min(6, attempt), state.remaining(provider)),
                )
            else:
                result = dict(manifest=receipt["manifest"], rows=receipt["rows"])
                state.update(ident, status="done", error=None, result=canonical(result))
                if i % 20 == 0:
                    atomic_json(health, dict(phase="backfill", updated_at=utcnow(), last=result))
                    print(ident[:12], result, flush=True)
            time.sleep(0.55)
    counts = state.counts(LANE)
    phase = (
        "complete"
        if all(r["status"] == "done" for r in counts)
        else "degraded"
        if any(r["status"] == "blocked" for r in counts)
        else "backfill"
    )
    atomic_json(health, dict(phase=phase, updated_at=utcnow()))
