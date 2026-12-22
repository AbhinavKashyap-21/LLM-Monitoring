import random

import pytest
from conftest import NOW

from llm_monitoring.runs import build_run

STALE = 900


def test_cost_counts_every_model_call_and_nothing_else(make_step):
    run = build_run([
        make_step(is_root=True, type="AGENT", cost=99),
        make_step(type="GENERATION", cost=0.02, tokens=100),
        make_step(type="GENERATION", cost=0.03, tokens=50, level="ERROR"),
        make_step(type="EMBEDDING", cost=0.001, tokens=7),
        make_step(type="TOOL", cost=99),
    ])
    assert run.cost == pytest.approx(0.051)
    assert (run.tokens, run.model_calls, run.failed_calls) == (157, 3, 1)


def test_a_call_without_a_cost_is_flagged_but_a_free_or_failed_call_is_not(make_step):
    run = build_run([
        make_step(is_root=True),
        make_step(type="GENERATION", cost=None, tokens=500),
        make_step(type="GENERATION", cost=0.0, tokens=500),
        make_step(type="GENERATION", cost=None, level="ERROR"),
    ])
    assert run.uncosted_calls == 1


def test_latency_is_the_root_step_and_not_the_sum_of_parallel_steps(make_step):
    run = build_run([make_step(start=NOW, end=NOW + 5, is_root=True)] + [make_step(start=NOW, end=NOW + 4) for _ in range(10)])
    assert run.latency == 5


def test_a_clock_that_moves_backwards_gives_zero_and_not_a_negative_latency(make_step):
    assert build_run([make_step(start=NOW, end=NOW - 3, is_root=True)]).latency == 0


def test_the_order_of_the_steps_does_not_matter(make_step):
    steps = [make_step(start=NOW, is_root=True)] + [
        make_step(start=NOW + n % 3, type="GENERATION", cost=0.1 * n) for n in range(8)
    ]
    expected = build_run(steps)
    for seed in range(20):
        random.Random(seed).shuffle(steps)
        assert build_run(steps) == expected


def test_a_child_that_starts_before_its_root_does_not_become_the_root(make_step):
    run = build_run([make_step(start=NOW - 1, name="child"), make_step(start=NOW, name="root", is_root=True)])
    assert run.start == NOW


def test_with_two_roots_the_first_one_decides(make_step):
    run = build_run([
        make_step(start=NOW, end=NOW + 1, is_root=True, workflow="first"),
        make_step(start=NOW + 5, end=NOW + 9, is_root=True, workflow="second", level="ERROR"),
    ])
    assert (run.workflow, run.latency, run.level) == ("first", 1, "DEFAULT")


def test_names_fall_back_when_the_trace_has_none(make_step):
    assert build_run([make_step(is_root=True, workflow=None, name="root-step")]).workflow == "root-step"
    assert build_run([make_step(workflow=None)]).workflow == "unnamed"


def test_no_steps_is_an_error():
    with pytest.raises(ValueError):
        build_run([])


@pytest.mark.parametrize(
    ("level", "message", "expected"),
    [
        ("DEFAULT", None, ("succeeded", None)),
        ("WARNING", "slow", ("succeeded", None)),
        ("ERROR", "timeout: 30 s", ("failed", "timeout")),
        ("ERROR", None, ("failed", "unknown")),
        ("ERROR", "Error code: 429", ("failed", "unknown")),
        ("ERROR", "timeouts: many", ("failed", "unknown")),
        ("WARNING", "cancelled: by the user", ("cancelled", None)),
        # A successful step whose text happens to start like a cancellation
        ("DEFAULT", "cancelled: order 7 as asked", ("succeeded", None)),
    ],
)
def test_outcome_of_a_finished_run(make_step, level, message, expected):
    run = build_run([make_step(is_root=True, level=level, message=message)])
    assert run.outcome(NOW + 10**6, STALE) == expected


def test_a_run_without_a_root_is_running_until_it_has_been_silent_too_long(make_step):
    run = build_run([make_step(start=NOW - 500, end=NOW - 400), make_step(start=NOW - 300, end=NOW - 100)])
    assert run.latency is None
    assert run.outcome(NOW, STALE) == ("running", None)
    assert run.outcome(NOW - 100 + STALE, STALE) == ("running", None)
    assert run.outcome(NOW - 100 + STALE + 1, STALE) == ("failed", "incomplete")


def test_a_root_that_has_started_but_not_ended_is_running(make_step):
    assert build_run([make_step(start=NOW, end=None, is_root=True)]).outcome(NOW + 1, STALE) == ("running", None)
