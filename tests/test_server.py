import threading
import time

import pytest
from conftest import NOW
from fastapi.testclient import TestClient

from llm_monitoring.config import Settings
from llm_monitoring.demo import demo_steps
from llm_monitoring.server import create_app
from llm_monitoring.store import Store


@pytest.fixture
def client(store):
    store.set("last_sync", NOW - 30)
    return TestClient(create_app(store, Settings(), langfuse_url="https://langfuse.test", clock=lambda: NOW))


def test_an_empty_dashboard_works(client):
    body = client.get("/api/overview").json()
    assert body["summary"]["runs"] == 0
    assert len(body["series"]) == 24
    assert client.get("/api/runs").json() == {"total": 0, "runs": []}


@pytest.mark.parametrize(
    "zone", ["Asia/Kolkata", "Asia/Calcutta", "Asia/Kathmandu", "Pacific/Chatham", "UTC", "Etc/GMT+12"]
)
def test_time_zones_browsers_report(client, zone):
    # Chrome still reports India as Asia/Calcutta, a name some servers do not know.
    assert client.get("/api/overview", params={"tz": zone}).status_code == 200


@pytest.mark.parametrize(
    "query",
    ["/api/overview?tz=Mars/Base", "/api/overview?tz=../../etc/passwd", "/api/overview?tz=", "/api/overview?period=2y",
     "/api/runs?sort=id;drop", "/api/runs?limit=0", "/api/runs?limit=100000", "/api/runs?offset=-1", "/api/runs?status=odd"],
)
def test_bad_parameters_are_refused(client, query):
    assert client.get(query).status_code == 422


def test_sorting_puts_runs_without_a_latency_last_in_both_directions(client, store, make_run, make_step):
    store.save_steps(make_run("slow", seconds=9) + make_run("fast", seconds=1) + [make_step("busy", NOW - 5)])
    order = lambda **q: [r["id"] for r in client.get("/api/runs", params={"sort": "latency", **q}).json()["runs"]]
    assert order() == ["slow", "fast", "busy"]
    assert order(descending=False) == ["fast", "slow", "busy"]


def test_pages_cover_every_run_once_even_when_the_sort_values_are_equal(client, store, make_run):
    for number in range(23):
        store.save_steps(make_run(f"r{number}", cost=0.01))
    seen = []
    for offset in range(0, 30, 5):
        body = client.get("/api/runs", params={"sort": "cost", "limit": 5, "offset": offset}).json()
        assert body["total"] == 23
        seen += [run["id"] for run in body["runs"]]
    assert len(seen) == len(set(seen)) == 23


def test_status_and_category_filters(client, store, make_run, make_step):
    store.save_steps(
        make_run("ok") + make_run("late", level="ERROR", message="timeout: 30 s")
        + make_run("key", level="ERROR", message="auth: no") + [make_step("dead", NOW - 5000)]
    )
    ids = lambda **q: {r["id"] for r in client.get("/api/runs", params=q).json()["runs"]}
    assert ids(status="failed") == {"late", "key", "dead"}
    assert ids(status="failed", category="timeout") == {"late"}
    assert ids(category="incomplete") == {"dead"}
    assert ids(status="succeeded", category="timeout") == set()


def test_run_detail(client, store, make_run):
    store.save_steps(make_run("a", cost=0.6, level="ERROR", message="timeout: 30 s", project_id="p1"))
    run = client.get("/api/runs/a").json()
    assert (run["status"], run["category"], run["message"], run["over_budget"]) == ("failed", "timeout", "30 s", True)
    assert run["langfuse_url"] == "https://langfuse.test/project/p1/traces/a"
    assert {step["is_root"] for step in run["steps"]} == {True, False}
    assert client.get("/api/runs/none").status_code == 404


def test_the_overview_adds_up(store):
    store.save_steps(demo_steps(NOW))
    client = TestClient(create_app(store, Settings(), demo=True, clock=lambda: NOW))
    for period in ("1h", "24h", "7d", "30d"):
        body = client.get("/api/overview", params={"period": period, "tz": "Asia/Kolkata"}).json()
        summary = body["summary"]
        assert summary["runs"] == client.get("/api/runs", params={"period": period}).json()["total"]
        for part in ("series", "workflows"):
            assert sum(line["runs"] for line in body[part]) == summary["runs"]
            assert sum(line["cost"] for line in body[part]) == pytest.approx(summary["cost"])
        assert sum(line["cost"] for line in body["models"]) == pytest.approx(summary["cost"])
        assert sum(line["runs"] for line in body["failures"]) == summary["failed"]


def test_a_password_protects_everything_except_the_health_check(store):
    client = TestClient(create_app(store, Settings(password="p4ss:word"), clock=lambda: NOW))
    for path in ("/", "/dashboard.js", "/dashboard.css", "/field.js", "/red-hat-text.woff2", "/api/overview", "/api/points", "/api/runs", "/api/runs.csv", "/api/runs/x"):
        assert client.get(path).status_code == 401
        assert client.get(path, auth=("admin", "wrong")).status_code == 401
        assert client.get(path, auth=("root", "p4ss:word")).status_code == 401
        assert client.get(path, auth=("admin", "p4ss:word")).status_code != 401
    assert client.get("/healthz").status_code == 200


def test_without_a_sign_in_everything_opens_even_if_a_password_is_set(store):
    client = TestClient(create_app(store, Settings(password="p4ssword", sign_in=False), clock=lambda: NOW))
    for path in ("/", "/dashboard.js", "/api/overview", "/api/points", "/api/runs", "/api/runs.csv"):
        assert client.get(path).status_code == 200


def test_headers_block_foreign_scripts_search_engines_and_caching(client):
    headers = client.get("/").headers
    assert "noindex" in headers["x-robots-tag"]
    assert "script-src 'self'" in headers["content-security-policy"]
    assert headers["cache-control"] == "no-store"


def test_a_failing_sync_is_shown_and_recovers_while_the_page_keeps_working(store, make_run):
    store.save_steps(make_run("a", time.time() - 60))
    rounds = threading.Semaphore(0)

    class FlakySync:
        broken = True

        def run_once(self):
            rounds.release()
            if self.broken:
                raise ConnectionError("secret-host refused")

    sync = FlakySync()

    def wait_for(expected):
        deadline = time.time() + 5
        while time.time() < deadline:
            body = client.get("/api/overview").json()
            if body["sync"]["problem"] == expected:
                return body
            time.sleep(0.01)
        pytest.fail(f"sync problem never became {expected}")

    with TestClient(create_app(store, Settings(sync_seconds=0.01), sync=sync)) as client:
        body = wait_for("ConnectionError")
        assert body["summary"]["runs"] == 1
        assert "secret-host" not in str(body)
        sync.broken = False
        wait_for(None)
    assert rounds.acquire(timeout=1)


def test_the_first_read_is_announced_and_is_not_an_alert(tmp_path, make_run):
    store = Store(tmp_path / "empty.db")
    saved, finish = threading.Event(), threading.Event()

    class SlowSync:
        def run_once(self):
            store.save_steps(make_run("old", NOW - 60))
            store.set("position", NOW - 30)
            saved.set()
            finish.wait(5)
            store.set("last_sync", NOW)

    with TestClient(create_app(store, Settings(), sync=SlowSync(), clock=lambda: NOW)) as client:
        assert saved.wait(5)
        body = client.get("/api/overview").json()
        assert body["sync"] == {"last": None, "problem": None, "first_read": True, "read_until": NOW - 30}
        assert (body["summary"]["runs"], body["alerts"]) == (1, [])
        finish.set()
        deadline = time.time() + 5
        while (body := client.get("/api/overview").json())["sync"]["first_read"] and time.time() < deadline:
            time.sleep(0.01)
        assert (body["sync"]["last"], body["sync"]["first_read"]) == (NOW, False)


def test_a_first_read_that_fails_is_an_alert(tmp_path):
    class BrokenSync:
        def run_once(self):
            raise ConnectionError

    with TestClient(create_app(Store(tmp_path / "empty.db"), Settings(), sync=BrokenSync(), clock=lambda: NOW)) as client:
        deadline = time.time() + 5
        while not (body := client.get("/api/overview").json())["sync"]["problem"] and time.time() < deadline:
            time.sleep(0.01)
        assert not body["sync"]["first_read"]
        assert [alert["name"] for alert in body["alerts"]] == ["sync"]


def test_an_exact_stretch_of_time_replaces_the_period(client, store, make_run):
    store.save_steps(make_run("old", NOW - 5 * 86400) + make_run("edge", NOW - 4 * 86400) + make_run("new", NOW - 60))
    stretch = {"since": NOW - 5 * 86400, "until": NOW - 4 * 86400}
    assert [r["id"] for r in client.get("/api/runs", params=stretch).json()["runs"]] == ["old"]
    body = client.get("/api/overview", params={**stretch, "period": "1h"}).json()
    assert (body["summary"]["runs"], body["since"], body["until"], body["now"]) == (1, *stretch.values(), NOW)
    assert [p["id"] for p in client.get("/api/points", params=stretch).json()["points"]] == ["old"]


@pytest.mark.parametrize(
    "query",
    [f"since={NOW - 60}", f"until={NOW}", f"since={NOW}&until={NOW - 60}", f"since={NOW}&until={NOW}", "since=nan&until=nan",
     f"since=-inf&until={NOW}", f"since=0&until={NOW}", f"since={NOW}&until={NOW + 9e6}", "since=1e300&until=1e301", "since=x&until=y"],
)
@pytest.mark.parametrize("path", ["overview", "runs", "points"])
def test_impossible_stretches_are_refused(client, path, query):
    assert client.get(f"/api/{path}?{query}").status_code == 422


def test_a_run_seen_in_an_earlier_stretch_is_judged_by_the_time_now(client, store, make_step):
    # It was still running when the stretch ended, and has been silent ever since.
    store.save_steps([make_step("dead", NOW - 7200)])
    run = client.get("/api/runs", params={"since": NOW - 7300, "until": NOW - 7100}).json()["runs"][0]
    assert (run["status"], run["category"]) == ("failed", "incomplete")


def test_the_comparison_needs_data_for_the_whole_stretch_before(client, store, make_run):
    store.save_steps(make_run("now", NOW - 60, cost=0.3) + make_run("before", NOW - 90_000, cost=0.1))
    previous = lambda **q: client.get("/api/overview", params=q).json()["previous"]
    assert previous() is None  # nothing says how far back the data goes
    store.set("complete_from", NOW - 2 * 86400 + 1)
    assert previous() is None  # one second short
    store.set("complete_from", NOW - 2 * 86400)
    assert (previous()["runs"], previous()["cost"]) == (1, pytest.approx(0.1))
    assert previous(period="7d") is None
    assert previous(workflow="other")["runs"] == 0


def test_no_comparison_with_days_that_retention_already_deleted(store):
    store.set("complete_from", 0)
    client = TestClient(create_app(store, Settings(retention_days=30), clock=lambda: NOW))
    assert client.get("/api/overview", params={"period": "7d"}).json()["previous"] is not None
    assert client.get("/api/overview", params={"period": "30d"}).json()["previous"] is None


def test_points_leave_out_runs_without_a_latency_and_say_so(client, store, make_run, make_step):
    store.save_steps(make_run("done") + [make_step("busy", NOW - 5)])
    body = client.get("/api/points").json()
    assert (body["total"], body["timed"], [p["id"] for p in body["points"]]) == (2, 1, ["done"])


def test_the_longest_error_can_be_searched_for(client, store, make_step):
    message = "timeout: " + "x" * 491
    store.save_steps([make_step("long", NOW - 60, end=NOW - 50, is_root=True, level="ERROR", message=message)])
    [error] = client.get("/api/overview").json()["errors"]
    assert len(error["message"]) > 200
    for text in (error["message"], message):
        assert client.get("/api/runs", params={"search": text}).json()["total"] == 1
        assert client.get("/api/runs.csv", params={"search": text}).text.count("\r\n") == 2


def test_search(client, store, make_run):
    store.save_steps(
        make_run("abc123", user_id="Zoë@x", level="ERROR", message="timeout: gave up after 100%")
        + make_run("def456", session_id="S_9")
    )
    found = lambda text, **q: {r["id"] for r in client.get("/api/runs", params={"search": text, **q}).json()["runs"]}
    assert found("ABC") == found("zoË") == found("100%") == found("  gave up ") == {"abc123"}
    assert found("s_9") == {"def456"}
    assert found("%") == {"abc123"}  # a plain character, not a wildcard
    assert found("abc", status="succeeded") == found("nobody") == set()
    assert found("") == found("   ") == {"abc123", "def456"}
    assert client.get("/api/runs", params={"search": "x" * 501}).status_code == 422


def test_the_page_loads_only_files_that_are_served(client):
    import re

    page = client.get("/").text
    wanted = set(re.findall(r'(?:src|href)="([\w.-]+)"', page))
    assert wanted
    seen = set()
    while wanted - seen:
        name = (wanted - seen).pop()
        seen.add(name)
        response = client.get(f"/{name}")
        assert response.status_code == 200, name
        if name.endswith((".js", ".css")):
            wanted |= set(re.findall(r'(?:from "\./|url\(")([\w.-]+)"', response.text))
    assert {"field.js", "charts.js", "detail.js", "format.js", "red-hat-text.woff2"} <= seen


@pytest.mark.parametrize("path", ["/index.html", "/FONT-LICENSE.txt", "/..%2fserver.py", "/%2e%2e/server.py", "/dashboard.js/x"])
def test_other_files_are_not_served(client, path):
    assert client.get(path).status_code == 404


def test_the_export_has_every_matching_run_and_no_live_formulas(client, store, make_run):
    import csv
    import io

    for number in range(30):
        store.save_steps(make_run(f"r{number:02}", NOW - 60 - number))
    store.save_steps(
        make_run("evil", NOW - 10, level="ERROR", message='timeout: =HYPERLINK("http://x","y"), "quoted"\nnext', user_id="@SUM(1)", session_id="Zoë")
    )
    response = client.get("/api/runs.csv", params={"tz": "Asia/Kolkata"})
    assert "attachment" in response.headers["content-disposition"]
    table = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(table) == 31
    evil = table[0]
    assert (evil["id"], evil["user_id"], evil["session_id"]) == ("evil", "'@SUM(1)", "Zoë")
    assert evil["message"].startswith("'=HYPERLINK")
    assert evil["start"] == "2026-12-22 17:29:50+05:30"
    assert not any(value.lstrip().startswith(("=", "+", "@")) for row in table for value in row.values())
    failed = client.get("/api/runs.csv", params={"status": "failed"}).text
    assert failed.count("\r\n") == 2
    assert client.get("/api/runs.csv", params={"status": "odd"}).status_code == 422
    assert client.get("/api/runs.csv", params={"search": "nobody"}).text.count("\r\n") == 1


def test_the_new_breakdowns_add_up_on_the_demo_data(store):
    store.save_steps(demo_steps(NOW))
    client = TestClient(create_app(store, Settings(), demo=True, clock=lambda: NOW))
    body = client.get("/api/overview", params={"period": "30d", "tz": "Asia/Kolkata"}).json()
    summary = body["summary"]
    assert sum(cell["runs"] for cell in body["hours"]) == summary["runs"]
    assert sum(cell["failed"] for cell in body["hours"]) == summary["failed"]
    assert sum(cell["cost"] for cell in body["hours"]) == pytest.approx(summary["cost"])
    for bucket in body["series"]:
        assert sum(bucket["cost_by_workflow"].values()) == pytest.approx(bucket["cost"])
    dearest = client.get("/api/runs", params={"period": "30d", "sort": "cost", "limit": 1}).json()["runs"][0]
    assert body["highlights"]["costliest"] == dearest


def test_the_demo_label_can_be_left_out_and_never_appears_on_real_data(store):
    def answer(**options):
        body = TestClient(create_app(store, Settings(), clock=lambda: NOW, **options)).get("/api/overview").json()
        return body["demo"], body["demo_label"]

    assert answer(demo=True) == (True, True)
    assert answer(demo=True, demo_label=False) == (True, False)
    assert answer() == (False, False)
    store.save_steps(demo_steps(NOW))
    page = TestClient(create_app(store, Settings(), demo=True, demo_label=False, clock=lambda: NOW))
    assert "demo-" not in page.get("/api/overview?period=30d").text
