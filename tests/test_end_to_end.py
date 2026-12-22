"""The example application, traced to a fake Langfuse, synced, and read back from the API."""
import importlib.util
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from llm_monitoring import RunFailure
from llm_monitoring.config import Settings
from llm_monitoring.server import create_app
from llm_monitoring.source import LangfuseSource
from llm_monitoring.sync import DAY, Sync

EXAMPLE = Path(__file__).parent.parent / "examples" / "support_answer.py"


def reply(text, model="priced-model", **usage):
    return {
        "id": "x", "object": "chat.completion", "created": 1, "model": model,
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
        **({"usage": usage} if usage else {}),
    }


@pytest.fixture
def example(langfuse, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("OPENAI_BASE_URL", langfuse.url)
    spec = importlib.util.spec_from_file_location("support_answer", EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.client = module.client.with_options(max_retries=0)
    return module


def test_every_kind_of_run_reaches_the_dashboard(example, langfuse, store):
    ask = lambda model="priced-model": example.answer("SECRET-QUESTION", model=model, user_id="u1", session_id="s1")
    usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "prompt_tokens_details": {"cached_tokens": 40}}

    langfuse.model_reply = reply("Yes", **usage)
    assert ask() == "Yes"
    langfuse.model_reply = reply("Yes", model="model-without-a-price", **usage)
    ask("model-without-a-price")
    langfuse.model_reply = reply("", **usage)
    with pytest.raises(RunFailure):
        ask()
    langfuse.model_status, langfuse.model_reply = 429, {"error": {"message": "slow down"}}
    with pytest.raises(Exception, match="429"):
        ask()
    langfuse.flush()

    source = LangfuseSource("pk-test", "sk-test", langfuse.url)
    langfuse.page_size = 3  # split runs across pages
    Sync(store, source.fetch_page, overlap_seconds=7200, backfill_seconds=DAY, retention_seconds=DAY).run_once()
    client = TestClient(create_app(store, Settings(min_runs=1), clock=lambda: time.time() + 1))

    runs = client.get("/api/runs", params={"sort": "start", "descending": False}).json()["runs"]
    assert [(r["status"], r["category"]) for r in runs] == [
        ("succeeded", None), ("succeeded", None), ("failed", "invalid_output"), ("failed", "rate_limit"),
    ]
    assert [r["cost"] for r in runs] == pytest.approx([0.12, 0, 0.12, 0])
    assert [r["uncosted_calls"] for r in runs] == [0, 1, 0, 0]
    assert [r["failed_calls"] for r in runs] == [0, 0, 0, 1]
    assert all((r["workflow"], r["environment"], r["user_id"]) == ("answer-support-question", "production", "u1") for r in runs)
    assert all(r["latency"] > 0 for r in runs)

    body = client.get("/api/overview").json()
    assert body["summary"]["failure_rate"] == 0.5
    assert body["summary"]["cost"] == pytest.approx(0.24)
    assert {alert["name"] for alert in body["alerts"]} == {"failure_rate", "uncosted_calls"}
    detail = client.get(f"/api/runs/{runs[0]['id']}")
    assert [s["name"] for s in detail.json()["steps"]] == ["answer-support-question", "find-documents", "draft-answer"]
    assert "SECRET-QUESTION" not in detail.text
