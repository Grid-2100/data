"""Collect mutable price series and retain successive distinct snapshots."""

from datetime import UTC, date, datetime, timedelta

from ..power.common import require, session
from ..state import task_id
from .archive import Poll, error_text, read, replay, store
from .prices import AGILE, LONDON, N2EX, REGIONS, agile, auction, elexon, market, tariff


def convert_pending(record, body):
    dataset, params, url = record["dataset"], record["parameters"], record["url"]
    if dataset == "neso-n2ex-day-ahead":
        return auction(body)
    if dataset == "octopus-agile-import":
        product, region = url.rstrip("/").split("/")[-2].removeprefix("E-1R-").rsplit("-", 1)
        require(region in REGIONS and len(region) == 1, "Unexpected tariff region")
        return agile(
            body,
            product,
            region,
            datetime.fromisoformat(params["period_from"]),
            datetime.fromisoformat(params["period_to"]),
        )
    if dataset == "elexon-mid":
        return elexon(body, datetime.fromisoformat(params["from"]).date(), mid=True)
    require(dataset == "elexon-system-prices", "Unknown price dataset")
    return elexon(body, date.fromisoformat(url.rsplit("/", 1)[1]))


def recover(guard, state, poll):
    # Yesterday's windows can disappear from the schedule. Replay without
    # touching checked_at or using a saved URL for a network request.
    root = guard.path("manifests/electricity/live")
    for pending in sorted(root.glob("*/pending-*.json")):
        try:
            record = read(pending)
            stream = task_id(
                record["dataset"], dict(url=record["url"], params=record["parameters"])
            )
            require(
                pending == root / record["dataset"] / f"pending-{stream}.json", "Wrong price stream"
            )
            latest = state.root / f"series-receipts/{stream}.json"
            replay(guard, pending, latest, record, lambda body: convert_pending(record, body), True)
        except Exception as exc:
            poll.errors[f"replay-{pending.parent.name}"] = error_text(exc)


def run(guard, state):
    poll = Poll(state, "live")
    recover(guard, state, poll)
    now = datetime.now(UTC)
    with session() as client:
        for offset in range(2):
            for kind in ("elexon-system-prices", "elexon-mid"):
                day = (now if kind == "elexon-mid" else now.astimezone(LONDON)).date() - timedelta(
                    days=offset
                )
                poll.check(f"{kind}-{offset}", lambda: market(client, guard, state, kind, day))

        def due(key, minutes):
            prior = poll.feeds.get(key)
            return not prior or now - datetime.fromisoformat(prior["checked_at"]) >= timedelta(
                minutes=minutes - 1
            )

        if due("n2ex", 30 if 8 <= now.hour <= 17 else 180):
            poll.check(
                "n2ex",
                lambda: store(
                    client,
                    guard,
                    state,
                    key="electricity/live/neso-n2ex-day-ahead",
                    dataset="neso-n2ex-day-ahead",
                    provider="neso",
                    url=N2EX,
                    extension="csv",
                    convert=auction,
                    limit=5 << 20,
                ),
            )
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        for region in REGIONS:
            key = f"agile-{region}"
            if due(key, 30 if 14 <= now.hour <= 19 else 180):
                poll.check(
                    key,
                    lambda: tariff(
                        client,
                        guard,
                        state,
                        AGILE,
                        region,
                        start,
                        start + timedelta(days=2),
                    ),
                )
    poll.finish()
