import statistics
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from conftest import NOW

from llm_monitoring.metrics import (
    DAY, HOUR, bucket_starts, by_hour, by_user, by_workflow, common_errors, failures, highlights, percentile, sample,
    series, summarise, with_outcomes,
)
from llm_monitoring.runs import build_run


def rows(*groups):
    return with_outcomes([build_run(steps) for steps in groups], NOW, 900)


@pytest.mark.parametrize(
    ("values", "fraction", "expected"),
    [([], 0.95, None), ([7], 0.95, 7), ([1, 3], 0.5, 2), ([3, 1, 2], 0, 1), ([3, 1, 2], 1, 3), ([5] * 100, 0.95, 5)],
)
def test_percentile(values, fraction, expected):
    assert percentile(values, fraction) == expected


def test_percentile_agrees_with_the_standard_library():
    values = [(n * 7919) % 1009 / 10 for n in range(500)]
    expected = statistics.quantiles(values, n=100, method="inclusive")
    assert percentile(values, 0.95) == pytest.approx(expected[94])
    assert percentile(values, 0.50) == pytest.approx(statistics.median(values))


def test_no_runs_gives_no_rate_instead_of_a_perfect_one():
    summary = summarise([])
    assert summary["runs"] == 0 and summary["cost"] == 0
    assert summary["failure_rate"] is summary["cost_per_run"] is summary["latency_p95"] is None


def test_the_failure_rate_leaves_out_cancelled_and_running_runs(make_run, make_step):
    summary = summarise(rows(
        make_run("ok"),
        make_run("bad", level="ERROR", message="timeout: x"),
        make_run("stopped", level="WARNING", message="cancelled: x"),
        [make_step("busy", NOW - 5)],
    ))
    assert [summary[s] for s in ("succeeded", "failed", "cancelled", "running")] == [1, 1, 1, 1]
    assert summary["failure_rate"] == 0.5


def test_only_cancelled_runs_give_no_failure_rate(make_run):
    assert summarise(rows(make_run("a", level="WARNING", message="cancelled: x")))["failure_rate"] is None


def test_latency_leaves_out_cancelled_runs_and_runs_that_died(make_run, make_step):
    summary = summarise(rows(
        make_run("ok", seconds=4),
        make_run("stopped", seconds=100, level="WARNING", message="cancelled: x"),
        [make_step("died", NOW - 5000)],
    ))
    assert summary["failed"] == 1
    assert summary["latency_p50"] == summary["latency_p95"] == 4


def test_cost_includes_failed_and_cancelled_runs_because_they_are_billed_too(make_run):
    summary = summarise(rows(make_run("a", cost=1), make_run("b", cost=2, level="ERROR"), make_run("c", cost=4, level="WARNING", message="cancelled: x")))
    assert summary["cost"] == 7


def test_many_tiny_costs_add_up_exactly(make_run):
    assert summarise(rows(*(make_run(str(n), cost=0.1) for n in range(1000))))["cost"] == 100.0


@pytest.mark.parametrize(("length", "buckets"), [(HOUR, 12), (DAY, 24), (7 * DAY, 7)])
def test_every_run_is_in_exactly_one_bucket(make_run, length, buckets):
    since = NOW - length
    groups = [make_run(str(n), since + n * length / 97) for n in range(97)]
    table = series(rows(*groups), since, NOW)
    assert len(table) in (buckets, buckets + 1)
    assert sum(bucket["runs"] for bucket in table) == 97
    assert sum(bucket["cost"] for bucket in table) == pytest.approx(0.97)


def test_a_run_exactly_on_a_boundary_belongs_to_the_later_bucket(make_run):
    table = series(rows(make_run("a", NOW - HOUR)), NOW - DAY, NOW)
    assert [bucket["runs"] for bucket in table] == [0] * 23 + [1]


def test_buckets_follow_a_half_hour_time_zone():
    india = ZoneInfo("Asia/Kolkata")
    for length in (HOUR, DAY, 7 * DAY):
        for start in bucket_starts(NOW - length, NOW, india)[1:]:
            local = datetime.fromtimestamp(start, india)
            assert local.second == 0
            assert local.minute % 5 == 0 if length == HOUR else local.minute == 0
            assert length < 7 * DAY or local.hour == 0


@pytest.mark.parametrize(
    ("first_day", "hours"),
    [("2026-03-27", 23), ("2026-10-23", 25)],  # the clocks change in Berlin on 29 March and 25 October
)
def test_days_with_a_clock_change_are_23_or_25_hours_long(first_day, hours):
    berlin = ZoneInfo("Europe/Berlin")
    since = datetime.fromisoformat(first_day).replace(tzinfo=berlin).timestamp()
    starts = bucket_starts(since, since + 5 * DAY, berlin)
    assert all(datetime.fromtimestamp(start, berlin).hour == 0 for start in starts)
    lengths = {round((b - a) / HOUR) for a, b in zip(starts, starts[1:])}
    assert lengths == {24, hours}


def test_hours_do_not_repeat_or_vanish_when_the_clocks_change():
    berlin = ZoneInfo("Europe/Berlin")
    since = datetime(2026, 10, 24, 12, tzinfo=berlin).timestamp()
    starts = bucket_starts(since, since + DAY, berlin)
    assert [b - a for a, b in zip(starts, starts[1:])] == [HOUR] * 23


@pytest.mark.parametrize("length", [HOUR, DAY, 7 * DAY])
def test_buckets_start_on_whole_seconds_whatever_the_time_is(length):
    for fraction in (0.1, 0.2836351, 0.9126277, 0.9999999):
        starts = bucket_starts(NOW + fraction - length, NOW + fraction, ZoneInfo("Asia/Kolkata"))
        assert all(start == int(start) and start % 300 == 0 for start in starts)


def test_failures_are_counted_by_category(make_run):
    table = failures(rows(
        make_run("a", level="ERROR", message="timeout: x"),
        make_run("b", level="ERROR", message="timeout: y"),
        make_run("c", level="ERROR", message="auth: z"),
        make_run("d"),
    ))
    assert table == [{"category": "timeout", "runs": 2}, {"category": "auth", "runs": 1}]


def test_workflows_are_listed_by_cost(make_run):
    table = by_workflow(rows(make_run("a", cost=1, workflow="cheap"), make_run("b", cost=5, workflow="dear")))
    assert [line["workflow"] for line in table] == ["dear", "cheap"]


def test_utc_days():
    starts = bucket_starts(NOW - 7 * DAY, NOW, timezone.utc)
    assert len(starts) == 8 and all(start % DAY == 0 for start in starts)


def test_a_sample_keeps_every_failure_and_spreads_the_rest():
    rows = [(number, "failed" if number % 100 == 7 else "succeeded", None) for number in range(1000)]
    kept = sample(rows, 100)
    assert len(kept) == 100
    assert kept == sorted(kept)
    assert sum(row[1] == "failed" for row in kept) == 10
    others = [row[0] for row in kept if row[1] != "failed"]
    assert max(b - a for a, b in zip(others, others[1:])) < 20


@pytest.mark.parametrize("size", [0, 1, 99, 100, 101])
def test_a_sample_is_never_too_long_and_never_drops_without_need(size):
    rows = [(number, "failed", None) for number in range(size)]
    kept = sample(rows, 100)
    assert len(kept) == len(set(kept)) == min(size, 100)


def test_hours_of_the_week_follow_the_viewers_clock(make_run):
    # NOW is Tuesday 12:00 UTC: Tuesday 17:30 in Kolkata, Wednesday 02:00 in Kiritimati.
    selected = rows(make_run("a", NOW, cost=0.1), make_run("b", NOW + 60, cost=0.2, level="ERROR", message="timeout: x"))
    expected = {"runs": 2, "failed": 1, "cost": pytest.approx(0.3)}
    assert by_hour(selected) == [{"day": 1, "hour": 12, **expected}]
    assert by_hour(selected, ZoneInfo("Asia/Kolkata")) == [{"day": 1, "hour": 17, **expected}]
    assert by_hour(selected, ZoneInfo("Pacific/Kiritimati")) == [{"day": 2, "hour": 2, **expected}]
    assert by_hour([]) == []


def test_users_are_ranked_by_cost_and_runs_without_one_are_left_out(make_run):
    selected = rows(
        make_run("a", cost=0.1, user_id="ann"), make_run("b", cost=0.1, user_id="ann"),
        make_run("c", cost=0.5, user_id="bob", level="ERROR", message="auth: no"), make_run("d", cost=9), make_run("e", cost=9, user_id=""),
    )
    assert [(u["user_id"], u["runs"], u["failed"]) for u in by_user(selected)] == [("bob", 1, 1), ("ann", 2, 0)]
    assert [u["user_id"] for u in by_user(selected, most=1)] == ["bob"]


def test_common_errors_count_the_same_text_once_per_category(make_run, make_step):
    selected = rows(
        make_run("a", NOW - 90, level="ERROR", message="timeout: 30 s"), make_run("b", NOW - 80, level="ERROR", message="timeout: 30 s"),
        make_run("c", NOW - 70, level="ERROR", message="auth: 30 s"), make_run("d", level="WARNING", message="cancelled: 30 s"),
        [make_step("dead", NOW - 9000)],
    )
    assert common_errors(selected) == [
        {"category": "timeout", "message": "30 s", "runs": 2, "last": NOW - 80},
        {"category": "auth", "message": "30 s", "runs": 1, "last": NOW - 70},
    ]


def test_highlights(make_run, make_step):
    selected = rows(
        make_run("cheap", NOW - 100, seconds=50, cost=0), make_run("dear", NOW - 90, cost=5),
        make_run("bad", NOW - 80, level="ERROR", message="auth: no"),
        make_run("stopped", NOW - 70, seconds=60, level="WARNING", message="cancelled: x"), [make_step("busy", NOW - 5)],
    )
    assert {name: row[0].id for name, row in highlights(selected).items()} == {
        "costliest": "dear", "slowest": "cheap", "latest_failure": "bad"}
    assert highlights([]) == {"costliest": None, "slowest": None, "latest_failure": None}
    assert highlights(rows(make_run("free", cost=0)))["costliest"] is None


def test_cost_by_workflow_adds_up_in_every_bucket(make_run):
    selected = rows(make_run("a", cost=0.1, workflow="x"), make_run("b", cost=0.2, workflow="y"), make_run("c", cost=0.3, workflow="y"))
    buckets = series(selected, NOW - HOUR, NOW)
    assert buckets[-1]["cost_by_workflow"] == {"x": pytest.approx(0.1), "y": pytest.approx(0.5)}
    assert buckets[0]["cost_by_workflow"] == {}
