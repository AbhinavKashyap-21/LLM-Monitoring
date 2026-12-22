import json
import logging
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest
from conftest import NOW
from fastapi.testclient import TestClient

from llm_monitoring.alerts import check, evaluate, webhook
from llm_monitoring.config import Settings
from llm_monitoring.server import create_app


@pytest.fixture
def synced(store):
    store.set("last_sync", NOW)
    return store


def state(store, settings=Settings(), now=NOW):
    return {alert.name: alert.firing for alert in evaluate(store, settings, now)}


def add_runs(store, make_run, good, bad, start=NOW - 600, **fields):
    for number in range(good + bad):
        failed = {"level": "ERROR", "message": "timeout: x"} if number < bad else {}
        store.save_steps(make_run(f"{start}-{number}", start, **failed, **fields))


def test_a_quiet_system_raises_nothing(synced):
    assert state(synced) == {
        "failure_rate": None, "latency": None, "daily_spend": False,
        "run_budget": False, "uncosted_calls": False, "sync": False,
    }


def test_the_failure_limit_itself_is_allowed(synced, make_run):
    add_runs(synced, make_run, good=95, bad=5)
    assert state(synced)["failure_rate"] is False
    add_runs(synced, make_run, good=0, bad=1, start=NOW - 500)
    assert state(synced)["failure_rate"] is True


def test_one_failure_in_a_quiet_hour_is_not_an_alert(synced, make_run):
    add_runs(synced, make_run, good=18, bad=1)
    assert state(synced)["failure_rate"] is None


def test_failures_older_than_an_hour_do_not_count(synced, make_run):
    add_runs(synced, make_run, good=0, bad=50, start=NOW - 3700)
    add_runs(synced, make_run, good=20, bad=0)
    assert state(synced)["failure_rate"] is False


def test_an_outage_that_kills_every_process_raises_the_failure_alert_only(synced, make_step):
    for number in range(20):
        synced.save_steps([make_step(f"r{number}", NOW - 1800)])
    result = state(synced)
    assert result["failure_rate"] is True
    assert result["latency"] is None


def test_latency(synced, make_run):
    add_runs(synced, make_run, good=30, bad=0, seconds=31)
    assert state(synced)["latency"] is True


def test_spend_and_the_most_expensive_run(synced, make_run):
    synced.save_steps(make_run("dear", cost=50.01, workflow="agent"))
    alerts = {alert.name: alert for alert in evaluate(synced, Settings(), NOW)}
    assert alerts["daily_spend"].firing and alerts["run_budget"].firing
    assert "agent, run dear" in alerts["run_budget"].text


def test_missing_costs_are_reported(synced, make_run):
    synced.save_steps(make_run("a", cost=None))
    assert state(synced)["uncosted_calls"] is True


def test_a_sync_that_stopped_or_never_ran(store):
    assert state(store)["sync"] is True
    store.set("last_sync", NOW - 599)
    assert state(store)["sync"] is False
    store.set("last_sync", NOW - 601)
    assert state(store)["sync"] is True
    assert state(store, Settings(sync_seconds=600))["sync"] is False


def test_one_message_when_it_starts_and_one_when_it_ends(synced, make_run):
    sent = []
    synced.save_steps(make_run("dear", cost=1))
    for _ in range(3):
        check(synced, Settings(), NOW, sent.append)
    assert len(sent) == 1 and sent[0].startswith("ALERT run_budget")
    later = NOW + 86400
    synced.set("last_sync", later)
    for _ in range(3):
        check(synced, Settings(), later, sent.append)
    assert len(sent) == 2 and sent[1].startswith("RESOLVED run_budget")


def test_an_alert_does_not_end_because_the_runs_stopped(synced, make_run):
    sent = []
    add_runs(synced, make_run, good=0, bad=20)
    check(synced, Settings(), NOW, sent.append)
    synced.set("last_sync", NOW + 7200)
    check(synced, Settings(), NOW + 7200, sent.append)
    assert [text.split(":")[0] for text in sent] == ["ALERT failure_rate"]


def test_a_message_that_could_not_be_sent_is_sent_at_the_next_check(synced, make_run):
    synced.save_steps(make_run("dear", cost=100))

    def broken(text):
        raise ConnectionError

    with pytest.raises(ConnectionError):
        check(synced, Settings(), NOW, broken)
    sent = []
    check(synced, Settings(), NOW, sent.append)
    assert len(sent) == 2


def test_the_webhook_posts_what_slack_expects_and_notices_a_refusal(monkeypatch):
    received, answers = [], [200, 403]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            self.send_response(answers.pop(0))
            self.end_headers()

        def log_message(self, *args):
            pass

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    send = webhook(f"http://127.0.0.1:{server.server_port}/hook")
    send("run <!channel> & co")
    assert received == [{"text": "run &lt;!channel&gt; &amp; co"}]
    with pytest.raises(Exception, match="403"):
        send("again")
    server.shutdown()


def test_the_webhook_address_never_reaches_the_log(monkeypatch, caplog, store):
    """Goes through the background thread, which logs the failure with its traceback."""
    answers = {"refused": 500, "moved": 302, "accepted": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            self.send_response(answers[self.path.split("/")[1]])
            self.end_headers()

        def log_message(self, *args):
            pass

    class NoSync:
        def run_once(self):
            raise RuntimeError("not part of this test")

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    logging.getLogger("httpx").setLevel(logging.NOTSET)  # as in a new process
    caplog.set_level(logging.INFO)
    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    here = f"http://127.0.0.1:{server.server_port}"
    addresses = [f"{here}/{answer}/T0KEN" for answer in answers]
    addresses += ["http://127.0.0.1:1/T0KEN", "http://no-such-host.invalid/T0KEN", "http://[T0KEN", "T0KEN"]
    for address in addresses:
        caplog.clear()
        store.set("alerts", {})
        with TestClient(create_app(store, Settings(), sync=NoSync(), send=webhook(address), clock=lambda: NOW)):
            deadline = time.time() + 15
            while time.time() < deadline and not (store.get("alerts") or "Alert check failed" in caplog.text):
                time.sleep(0.01)
        text = caplog.text
        assert ("Alert check failed" in text) is ("accepted" not in address), address
        assert "T0KEN" not in text and "no-such-host" not in text and str(server.server_port) not in text
    server.shutdown()
