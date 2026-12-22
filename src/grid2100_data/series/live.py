"""Collect mutable price series and retain successive distinct snapshots."""

from datetime import UTC, datetime, timedelta

from ..power.common import session
from .archive import Poll, store
from .prices import AGILE, LONDON, N2EX, REGIONS, auction, market, tariff


def run(guard, state):
    poll = Poll(state, "live")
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
