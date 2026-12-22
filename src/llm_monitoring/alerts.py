"""Phase 4: compares recent runs with the limits and notifies when an alert starts or ends."""
import logging
from dataclasses import dataclass

from .metrics import DAY, HOUR, summarise, with_outcomes


@dataclass(frozen=True)
class Alert:
    name: str
    firing: bool | None  # None means there is not enough data to say
    text: str


def evaluate(store, settings, now):
    """Return the current state of every alert."""
    stale = settings.stale_minutes * 60
    rows = with_outcomes(store.runs(now - DAY, now), now, stale)
    day = summarise(rows)
    hour = summarise([row for row in rows if row[0].start >= now - HOUR])
    judged = hour["succeeded"] + hour["failed"]
    enough = judged >= settings.min_runs
    dearest = max(rows, key=lambda row: row[0].cost, default=None)
    last_sync = store.get("last_sync")
    # Three missed syncs, but never less than ten minutes.
    sync_limit = max(3 * settings.sync_seconds, 600)

    alerts = [
        Alert(
            "failure_rate",
            hour["failure_rate"] > settings.max_failure_rate if enough else None,
            f"{hour['failed']} of {judged} runs failed in the last hour"
            f" (limit {settings.max_failure_rate:.1%})",
        ),
        Alert(
            "latency",
            hour["latency_p95"] > settings.max_p95_seconds
            if enough and hour["latency_p95"] is not None
            else None,
            f"p95 run latency was {hour['latency_p95'] or 0:.1f} s in the last hour"
            f" (limit {settings.max_p95_seconds:g} s)",
        ),
        Alert(
            "daily_spend",
            day["cost"] > settings.daily_budget_usd,
            f"Runs cost ${day['cost']:.2f} in the last 24 hours (limit ${settings.daily_budget_usd:.2f})",
        ),
        Alert(
            "run_budget",
            dearest is not None and dearest[0].cost > settings.run_budget_usd,
            "No runs in the last 24 hours"
            if dearest is None
            else f"The most expensive run in the last 24 hours cost ${dearest[0].cost:.2f}"
            f" (limit ${settings.run_budget_usd:.2f}): {dearest[0].workflow}, run {dearest[0].id}",
        ),
        Alert(
            "uncosted_calls",
            day["uncosted_calls"] > 0,
            f"{day['uncosted_calls']} model calls in the last 24 hours have no cost,"
            " so the spend shown is too low",
        ),
        Alert(
            "sync",
            last_sync is None or now - last_sync > sync_limit,
            "The dashboard has never read data from Langfuse"
            if last_sync is None
            else f"The dashboard last read data from Langfuse {(now - last_sync) / 60:.0f} minutes ago",
        ),
    ]
    return alerts


def check(store, settings, now, send):
    """Send one message for each alert that started or ended since the last check.

    An alert with too little data keeps its previous state. If sending fails, the state is not
    saved, so the message is sent again at the next check.
    """
    alerts = evaluate(store, settings, now)
    states = store.get("alerts", {})
    for alert in alerts:
        if alert.firing is None or alert.firing == states.get(alert.name, False):
            continue
        send(f"{'ALERT' if alert.firing else 'RESOLVED'} {alert.name}: {alert.text}")
        states[alert.name] = alert.firing
        store.set("alerts", states)
    return alerts


def webhook(url):
    """Return a send function that posts {"text": ...}, the format Slack webhooks accept.

    Anyone who has the address can post to the channel, so it must stay out of the log: httpx
    writes the address of every request at INFO, and puts it in the text of its errors.
    """
    import httpx

    logging.getLogger("httpx").setLevel(logging.WARNING)

    def send(text):
        # Slack reads <...> as a link or a mention, and workflow names can contain anything.
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        try:
            response = httpx.post(url, json={"text": text}, timeout=10)
        except Exception as exc:
            raise ConnectionError(f"The alert webhook could not be reached: {type(exc).__name__}") from None
        if not response.is_success:
            raise ConnectionError(f"The alert webhook answered with status {response.status_code}")

    return send
