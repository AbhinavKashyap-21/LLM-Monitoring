"""Phase 3b: the figures on the dashboard, calculated from runs. No network or database access.

The definitions are in the "Metric definitions" section of the documentation.
"""
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from math import fsum

from .categories import message_detail

HOUR = 3600
DAY = 24 * HOUR
STATUSES = ("succeeded", "failed", "cancelled", "running")


def percentile(values, fraction):
    """Linear interpolation between the two nearest values. None when there are no values."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def with_outcomes(runs, now, stale_seconds):
    """Return [(run, status, failure category)]."""
    return [(run, *run.outcome(now, stale_seconds)) for run in runs]


def summarise(rows):
    """Headline figures for [(run, status, category)]."""
    counts = {status: 0 for status in STATUSES}
    for _, status, _ in rows:
        counts[status] += 1
    judged = counts["succeeded"] + counts["failed"]
    costs = [run.cost for run, _, _ in rows]
    # Cancelled runs stopped early and incomplete runs never ended, so neither has a real latency.
    latencies = [run.latency for run, status, _ in rows if status in ("succeeded", "failed") and run.end is not None]
    return {
        "runs": len(rows),
        **counts,
        "failure_rate": counts["failed"] / judged if judged else None,
        "cost": fsum(costs),
        "cost_per_run": fsum(costs) / len(costs) if costs else None,
        "cost_p95": percentile(costs, 0.95),
        "latency_p50": percentile(latencies, 0.50),
        "latency_p95": percentile(latencies, 0.95),
        "tokens": sum(run.tokens for run, _, _ in rows),
        "uncosted_calls": sum(run.uncosted_calls for run, _, _ in rows),
        "uncosted_runs": sum(run.uncosted_calls > 0 for run, _, _ in rows),
    }


def bucket_starts(since, until, tz):
    """Start times of the chart buckets covering [since, until), aligned to the viewer's clock."""
    length = until - since
    # Whole seconds, so that a bucket never starts at 18:59:59.9999998 and is labelled 18:59.
    whole = int(since)
    local = datetime.fromtimestamp(whole, tz)
    if length > 48 * HOUR:
        # Days are stepped on the calendar, because a day with a clock change is not 24 hours.
        day = local.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
        starts = []
        while day.timestamp() < until:
            starts.append(day.timestamp())
            day += timedelta(days=1)
        return starts
    step = HOUR if length > 2 * HOUR else 300
    start, starts = whole - (local.minute * 60 + local.second) % step, []
    while start < until:
        starts.append(start)
        start += step
    return starts


def series(rows, since, until, tz=timezone.utc):
    """Headline figures for each chart bucket, including the empty ones."""
    starts = bucket_starts(since, until, tz)
    buckets = [[] for _ in starts]
    for row in rows:
        buckets[bisect_right(starts, row[0].start) - 1].append(row)
    return [
        {"start": start, **summarise(bucket), "cost_by_workflow": _cost_by_workflow(bucket)}
        for start, bucket in zip(starts, buckets)
    ]


def _cost_by_workflow(rows):
    costs = {}
    for run, _, _ in rows:
        costs.setdefault(run.workflow, []).append(run.cost)
    return {name: fsum(values) for name, values in sorted(costs.items())}


def by_hour(rows, tz=timezone.utc):
    """Runs, failures and cost for each hour of the week on the viewer's clock. Monday is day 0; empty hours are left out."""
    cells = {}
    for run, status, _ in rows:
        local = datetime.fromtimestamp(run.start, tz)
        cell = cells.setdefault((local.weekday(), local.hour), {"runs": 0, "failed": 0, "cost": 0.0})
        cell["runs"] += 1
        cell["failed"] += status == "failed"
        cell["cost"] += run.cost
    return [{"day": day, "hour": hour, **cell} for (day, hour), cell in sorted(cells.items())]


def by_user(rows, most=5):
    """The users with the highest cost. Runs without a user are left out."""
    groups = {}
    for row in rows:
        if row[0].user_id:
            groups.setdefault(row[0].user_id, []).append(row)
    table = [
        {
            "user_id": name,
            "runs": len(group),
            "failed": sum(status == "failed" for _, status, _ in group),
            "cost": fsum(run.cost for run, _, _ in group),
        }
        for name, group in groups.items()
    ]
    return sorted(table, key=lambda line: (-line["cost"], line["user_id"]))[:most]


def common_errors(rows, most=5):
    """The error messages that occur most: [{message, category, runs, last}]. Runs that died left no message."""
    groups = {}
    for run, status, category in rows:
        text = message_detail(run.message) if status == "failed" else None
        if text:
            line = groups.setdefault((category, text), {"category": category, "message": text, "runs": 0, "last": run.start})
            line["runs"] += 1
            line["last"] = max(line["last"], run.start)
    return sorted(groups.values(), key=lambda line: (-line["runs"], -line["last"], line["message"]))[:most]


def highlights(rows):
    """The rows worth opening first: the costliest run, the slowest run and the latest failure. None where there is none."""
    timed = [row for row in rows if row[1] in ("succeeded", "failed") and row[0].latency is not None]
    failed = [row for row in rows if row[1] == "failed"]
    priced = [row for row in rows if row[0].cost > 0]
    return {
        "costliest": max(priced, key=lambda row: (row[0].cost, row[0].id), default=None),
        "slowest": max(timed, key=lambda row: (row[0].latency, row[0].id), default=None),
        "latest_failure": max(failed, key=lambda row: (row[0].start, row[0].id), default=None),
    }


def failures(rows):
    """Number of failed runs per category, most common first."""
    counts = {}
    for _, status, category in rows:
        if status == "failed":
            counts[category] = counts.get(category, 0) + 1
    return [
        {"category": category, "runs": count}
        for category, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def by_workflow(rows):
    """Headline figures per workflow, most expensive first."""
    groups = {}
    for row in rows:
        groups.setdefault(row[0].workflow, []).append(row)
    table = [{"workflow": name, **summarise(group)} for name, group in groups.items()]
    return sorted(table, key=lambda line: (-line["cost"], line["workflow"]))


def sample(rows, most):
    """At most `most` rows: failed runs first, then an even spread of the rest. Keeps the order."""
    if len(rows) <= most:
        return rows
    failed = [index for index, row in enumerate(rows) if row[1] == "failed"]
    others = [index for index, row in enumerate(rows) if row[1] != "failed"]
    kept = _spread(failed, most)
    kept += _spread(others, most - len(kept))
    return [rows[index] for index in sorted(kept)]


def _spread(items, most):
    if len(items) <= most:
        return items
    return [items[index * len(items) // most] for index in range(most)]
