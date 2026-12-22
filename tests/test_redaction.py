import json

import pytest

from llm_monitoring import monitored_run
from llm_monitoring.redaction import RedactingExporter, redact
from llm_monitoring.source import LangfuseSource
from llm_monitoring.verify import verify_connection

KEY = "sk-" + "a1B2" * 8


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Write to asha.rao+x@mail.example.co.in today", "Write to [email] today"),
        ("Call +91 98765 43210 now", "Call [phone] now"),
        ("Call +1 (415) 555-0132.", "Call [phone]."),
        ("Mobile 9876543210", "Mobile [phone]"),
        ("Card 4111 1111 1111 1111 please", "Card [card] please"),
        (f"key={KEY}", "key=[key]"),
        ("Authorization: Bearer abc.def-ghi_jkl", "Authorization: Bearer [key]"),
        ("ईमेल: asha@example.com।", "ईमेल: [email]।"),
    ],
)
def test_personal_data_is_removed(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "", "Order 1234567890123456 shipped",  # fails the card check
        "Unix time 1797940800", "2026-12-22 14:45:16", "3.14159265358979", "task-based risk-averse",
        "Run 7f2a9876543210bc", "@observe and @app.route", "Total 9,876,543,210",
    ],
)
def test_ordinary_text_is_left_alone(text):
    assert redact(text) == text


def test_json_stays_valid_even_when_an_escape_touches_the_address():
    before = {"text": "Hi\nbob@example.com", "n": 9876543210, "list": [None, True, "x"], "ünï": "ok"}
    text = redact(json.dumps(before))
    assert json.loads(text) == {**before, "text": "Hi\n[email]"}


def test_json_inside_json_is_cleaned_too():
    inner = json.dumps({"to": "\nbob@example.com"})
    assert json.loads(json.loads(redact(json.dumps({"arguments": inner})))["arguments"]) == {"to": "\n[email]"}


def test_text_that_only_looks_like_json_is_still_cleaned():
    assert redact("[note] bob@example.com") == "[note] [email]"
    assert redact('{"cut off": "bob@example.com') == '{"cut off": "[email]'


def test_nothing_personal_leaves_the_application_by_any_route(langfuse, monkeypatch):
    bodies = []
    receive = langfuse.receive
    monkeypatch.setattr(langfuse, "receive", lambda body: (bodies.append(body), receive(body)))
    with pytest.raises(ValueError):
        with monitored_run("answer", input={"from": "bob@example.com"}, metadata={"contact": "bob@example.com"}) as run:
            with run.start_as_current_observation(name="step", input="bob@example.com") as step:
                step.update(output=["bob@example.com"])
                raise ValueError("The provider said: bob@example.com is not allowed")
    langfuse.flush()
    # The raw bytes, so that status texts and exception events are covered as well.
    assert bodies and b"bob@example.com" not in b"".join(bodies)
    [root] = [o for o in langfuse.observations if o["isRootObservation"]]
    assert root["statusMessage"] == "unknown: The provider said: [email] is not allowed"


def test_token_counts_that_look_like_phone_numbers_are_kept(langfuse):
    with monitored_run("answer") as run:
        with run.start_as_current_observation(name="call", as_type="generation", model="priced-model",
                                              usage_details={"input": 9876543210, "total": 9876543210}):
            pass
    langfuse.flush()
    [call] = [o for o in langfuse.observations if o["type"] == "GENERATION"]
    assert call["usageDetails"]["total"] == 9876543210


def test_nothing_is_sent_when_cleaning_fails():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    def broken(text):
        raise RuntimeError

    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(RedactingExporter(memory, broken)))
    with provider.get_tracer("t").start_as_current_span("s", attributes={"input": "bob@example.com"}):
        pass
    assert memory.get_finished_spans() == ()


def test_langfuse_is_asked_for_real_time_ingestion(langfuse):
    langfuse.raw.clear()
    with monitored_run("answer"):
        pass
    langfuse.flush()
    [headers] = [headers for path, headers in langfuse.raw if "otel" in path]
    assert headers["x-langfuse-ingestion-version"] == "4"
    assert headers["Authorization"].startswith("Basic ")


def source(langfuse):
    return LangfuseSource("pk-test", "sk-test", langfuse.url)


def test_verify_passes_on_a_working_connection(langfuse, capsys):
    assert verify_connection(source(langfuse), langfuse.url) == 0
    assert capsys.readouterr().out.count("ok ") == 3
    assert langfuse.observations[0]["traceId"]


def test_verify_explains_refused_keys_and_sends_nothing(langfuse, capsys):
    langfuse.failures += [401]
    assert verify_connection(source(langfuse), langfuse.url) == 1
    assert "pk-lf-" in capsys.readouterr().out
    langfuse.flush()
    assert langfuse.observations == []


def test_verify_notices_a_run_that_never_arrives(langfuse, monkeypatch, capsys):
    monkeypatch.setattr(langfuse, "receive", lambda body: None)
    assert verify_connection(source(langfuse), langfuse.url, wait_seconds=0) == 1
    assert "0 of its 2 steps" in capsys.readouterr().out


def test_verify_when_langfuse_cannot_be_reached(capsys):
    assert verify_connection(LangfuseSource("pk", "sk", "http://127.0.0.1:9"), "http://127.0.0.1:9") == 1
    assert "could not be reached" in capsys.readouterr().out
