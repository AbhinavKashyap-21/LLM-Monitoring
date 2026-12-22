import threading

import pytest
from conftest import NOW

from llm_monitoring.store import Store
from llm_monitoring.sync import DAY, WINDOW, Sync, SyncError

HOUR = 3600


class Pages:
    """Stands in for Langfuse: serves steps by start time, newest first, like the real API."""

    def __init__(self, steps=(), size=2):
        self.steps = list(steps)
        self.size = size
        self.calls = []
        self.fail_on_call = None

    def __call__(self, since, until, cursor):
        self.calls.append((since, until, cursor))
        if self.fail_on_call == len(self.calls):
            raise ConnectionError("Langfuse is away")
        found = sorted((s for s in self.steps if since <= s.start < until), key=lambda s: -s.start)
        first = int(cursor or 0)
        last = first + self.size
        return found[first:last], str(last) if last < len(found) else None


def make_sync(store, pages, now=NOW, **options):
    settings = {"overlap_seconds": 2 * HOUR, "backfill_seconds": 30 * DAY, "retention_seconds": 90 * DAY, **options}
    return Sync(store, pages, clock=lambda: now, **settings)


def test_a_run_survives_the_round_trip(store, make_run):
    store.save_steps(make_run("a", user_id='Zoë "x"; DROP TABLE runs;--', session_id="s"))
    run = store.run("a")
    assert (run.user_id, run.cost, run.latency) == ('Zoë "x"; DROP TABLE runs;--', 0.01, 2.0)
    assert [step.is_root for step in store.steps("a")] == [False, True]


def test_saving_twice_changes_nothing(store, make_run):
    steps = make_run("a")
    store.save_steps(steps)
    before = store.runs(0, NOW)
    store.save_steps(steps)
    assert store.runs(0, NOW) == before


def test_steps_of_one_run_can_arrive_in_different_batches(store, make_run):
    root, call = make_run("a")
    store.save_steps([call])
    assert store.run("a").end is None
    store.save_steps([root])
    assert (store.run("a").end, store.run("a").cost) == (root.end, 0.01)


def test_the_period_includes_its_start_and_excludes_its_end(store, make_run):
    store.save_steps(make_run("start", NOW - 100) + make_run("end", NOW))
    assert [run.id for run in store.runs(NOW - 100, NOW)] == ["start"]


def test_filters(store, make_run):
    store.save_steps(make_run("a", environment="production") + make_run("b", environment="staging", workflow="other"))
    assert [run.id for run in store.runs(0, NOW, environment="staging")] == ["b"]
    assert store.runs(0, NOW, environment="staging", workflow="answer") == []
    assert store.runs(0, NOW, environment="") == []
    assert store.filters() == {"environment": ["production", "staging"], "workflow": ["answer", "other"]}


def test_cost_per_model(store, make_step):
    store.save_steps([
        make_step(is_root=True),
        make_step(type="GENERATION", model="big", cost=0.5, tokens=10),
        make_step(type="GENERATION", model="big", cost=None, level="ERROR"),
        make_step(type="GENERATION", model=None, cost=None, tokens=3),
        make_step(type="TOOL", model="not-a-call"),
    ])
    assert store.models(0, NOW) == [
        {"model": "big", "calls": 2, "failed_calls": 1, "tokens": 10, "cost": 0.5},
        {"model": "unknown", "calls": 1, "failed_calls": 0, "tokens": 3, "cost": 0},
    ]


def test_deleting_a_user_leaves_nothing_of_them(store, make_run):
    store.save_steps(make_run("a", user_id="u1") + make_run("b", user_id="u2"))
    assert store.delete_user("u1") == 1
    assert store.run("a") is None and store.steps("a") == []
    assert store.run("b") and len(store.steps("b")) == 2


def test_threads_can_write_and_read_together(store, make_run):
    errors = []

    def write(number):
        try:
            for index in range(10):
                store.save_steps(make_run(f"{number}-{index}"))
                store.runs(0, NOW)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(number,)) for number in range(6)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert errors == []
    assert len(store.runs(0, NOW)) == 60


def test_the_store_survives_a_restart(tmp_path, make_run):
    Store(tmp_path / "x.db").save_steps(make_run("a"))
    assert Store(tmp_path / "x.db").run("a")


def test_the_first_sync_reads_every_page_of_every_window(store, make_run):
    steps = [step for day in range(29) for step in make_run(f"r{day}", NOW - 100 - day * DAY)]
    pages = Pages(steps, size=1)
    assert make_sync(store, pages).run_once() == 58
    assert len(store.runs(0, NOW)) == 29
    assert store.get("position") == store.get("last_sync") == NOW


def test_the_next_sync_only_reads_the_overlap(store):
    pages = Pages()
    make_sync(store, pages).run_once()
    pages.calls.clear()
    make_sync(store, pages, now=NOW + 60).run_once()
    [(since, until, _)] = pages.calls
    assert since == NOW - 2 * HOUR
    assert until > NOW + 60


def test_the_root_of_a_long_run_is_found_behind_the_position(store, make_run):
    root, call = make_run("long", NOW - HOUR, seconds=HOUR + 30)
    pages = Pages([call])
    make_sync(store, pages).run_once()
    assert store.run("long").end is None
    pages.steps.append(root)  # it ends, but is filed under its start an hour ago
    make_sync(store, pages, now=NOW + 60).run_once()
    assert store.run("long").latency == HOUR + 30


def test_reading_a_quiet_month_takes_few_requests(store):
    """The dashboard does this at every start on a host without a disk, and Langfuse's free plan allows 30 a minute."""
    pages = Pages()
    make_sync(store, pages).run_once()
    assert len(pages.calls) == 5


def test_a_failure_halfway_keeps_finished_windows_and_loses_nothing(store, make_run):
    steps = [step for week in range(5) for step in make_run(f"r{week}", NOW - 100 - week * WINDOW)]
    pages = Pages(steps, size=1)
    pages.fail_on_call = 4  # after the first page of the second window
    with pytest.raises(ConnectionError):
        make_sync(store, pages, backfill_seconds=5 * WINDOW).run_once()
    assert store.get("position") == NOW - 4 * WINDOW
    assert store.get("last_sync") is None
    pages.fail_on_call = None
    make_sync(store, pages, backfill_seconds=5 * WINDOW).run_once()
    assert len(store.runs(0, NOW)) == 5
    assert all(run.end for run in store.runs(0, NOW))


def test_an_empty_page_with_a_cursor_is_not_the_end(store, make_run):
    steps = make_run("a")
    answers = iter([([], "1"), ([], "2"), (steps, None)])
    make_sync(store, lambda *_: next(answers), backfill_seconds=HOUR).run_once()
    assert store.run("a")


def test_a_repeating_cursor_stops_instead_of_looping_for_ever(store):
    with pytest.raises(SyncError):
        make_sync(store, lambda *_: ([], "same")).run_once()


def test_runs_cut_in_half_by_the_first_sync_are_not_reported_as_failures(store, make_step):
    begin = NOW - 30 * DAY
    cut = make_step("cut", begin + 5)
    died = make_step("died", begin + 3 * HOUR)
    make_sync(store, Pages([cut, died])).run_once()
    assert [run.id for run in store.runs(0, NOW)] == ["died"]


def test_old_runs_are_removed(store, make_run):
    store.save_steps(make_run("old", NOW - 91 * DAY) + make_run("new", NOW - 89 * DAY))
    make_sync(store, Pages()).run_once()
    assert store.run("old") is None and store.steps("old") == []
    assert store.run("new")


def test_a_clock_set_back_does_not_leave_a_gap(store, make_run):
    make_sync(store, Pages(), now=NOW + DAY).run_once()
    make_sync(store, Pages(make_run("a", NOW - 100)), now=NOW).run_once()
    assert store.run("a")
    assert store.get("position") == NOW


def test_an_application_clock_slightly_ahead_is_still_read(store, make_run):
    make_sync(store, Pages(make_run("ahead", NOW + 120))).run_once()
    assert store.run("ahead")
