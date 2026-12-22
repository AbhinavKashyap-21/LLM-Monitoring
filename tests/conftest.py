import gzip
import itertools
import json
import os
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from llm_monitoring.runs import Step
from llm_monitoring.store import Store

NOW = 1_797_940_800.0  # 2026-12-22 12:00 UTC
PRICES = {"priced-model": 0.001}  # USD per token


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


@pytest.fixture
def make_step():
    """Build steps with only the fields a test cares about."""
    numbers = itertools.count(1)

    def make(run_id="run-1", start=NOW - 60, **fields):
        fields.setdefault("id", f"step-{next(numbers)}")
        fields.setdefault("end", start + 1)
        if fields.get("is_root"):
            fields.setdefault("workflow", "answer")
        return Step(run_id=run_id, start=start, **fields)

    return make


@pytest.fixture
def make_run(make_step):
    """Return the steps of one simple run: a root step and one model call."""

    def make(run_id, start=NOW - 60, seconds=2.0, cost=0.01, level="DEFAULT", message=None, **fields):
        return [
            make_step(run_id, start, end=start + seconds, is_root=True, id=f"{run_id}-root",
                      type="AGENT", level=level, message=message, **fields),
            make_step(run_id, start, end=start + seconds, id=f"{run_id}-call", type="GENERATION",
                      model="m", tokens=10, cost=cost),
        ]

    return make


class FakeLangfuse:
    """A small Langfuse: accepts OpenTelemetry traces and serves them from the Observations API."""

    def __init__(self):
        self.observations = []
        self.scores = []
        self.requests = []
        self.failures = []  # HTTP status codes to answer the next reads with
        self.raw = []
        self.page_size = None
        self.model_reply = {}
        self.model_status = 200
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body, headers=()):
                data = json.dumps(body).encode()
                self.send_response(status)
                for name, value in (("content-type", "application/json"), ("content-length", str(len(data))), *headers):
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                url = urlparse(self.path)
                query = {name: values[0] for name, values in parse_qs(url.query).items()}
                fake.requests.append((url.path, query))
                if fake.failures:
                    return self.reply(fake.failures.pop(0), {"message": "no"}, [("retry-after-ms", "1")])
                self.reply(200, fake.page(query))

            def do_POST(self):
                fake.raw.append((self.path, self.headers))
                body = self.rfile.read(int(self.headers["content-length"]))
                if self.headers.get("content-encoding") == "gzip":
                    body = gzip.decompress(body)
                if self.path.endswith("/chat/completions"):
                    return self.reply(fake.model_status, fake.model_reply)
                if "otel" in self.path:
                    fake.receive(body)
                elif self.path.endswith("/scores"):
                    fake.scores += json.loads(body)
                self.reply(200, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def receive(self, body):
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

        request = ExportTraceServiceRequest.FromString(body)
        for resource in request.resource_spans:
            for scope in resource.scope_spans:
                self.observations += [self.to_observation(span) for span in scope.spans]

    @staticmethod
    def to_observation(span):
        attributes = {a.key: getattr(a.value, a.value.WhichOneof("value") or "string_value") for a in span.attributes}
        get = lambda name: attributes.get(f"langfuse.observation.{name}")
        iso = lambda nanoseconds: datetime.fromtimestamp(nanoseconds / 1e9, timezone.utc).isoformat()
        usage = json.loads(get("usage_details") or "{}")
        sent_cost = json.loads(get("cost_details") or "{}")
        # Like Langfuse: subtract the cached tokens OpenAI includes, and keep separate buckets.
        if "prompt_tokens" in usage:
            cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            usage = {"input": usage["prompt_tokens"] - cached, "input_cached_tokens": cached,
                     "output": usage["completion_tokens"], "total": usage["total_tokens"]}
        model = get("model.name")
        price = PRICES.get(model)
        cost = {"total": usage["total"] * price} if usage and price is not None else sent_cost
        return {
            "id": span.span_id.hex(),
            "traceId": span.trace_id.hex(),
            "projectId": "project-1",
            "parentObservationId": span.parent_span_id.hex() or None,
            "isRootObservation": not span.parent_span_id,
            "type": (get("type") or "span").upper(),
            "name": span.name,
            "startTime": iso(span.start_time_unix_nano),
            "endTime": iso(span.end_time_unix_nano),
            "level": get("level") or ("ERROR" if span.status.code == 2 else "DEFAULT"),
            "statusMessage": get("status_message") or span.status.message or None,
            "environment": attributes.get("langfuse.environment", "default"),
            "traceName": attributes.get("langfuse.trace.name"),
            "userId": attributes.get("user.id"),
            "sessionId": attributes.get("session.id"),
            "model": model,
            "usageDetails": usage,
            "input": get("input"),
            "costDetails": cost,
            "totalCost": cost.get("total", 0),
        }

    def page(self, query):
        if "traceId" in query:
            found = [o for o in self.observations if o["traceId"] == query["traceId"] and o["isRootObservation"]]
            return {"data": found, "meta": {}}
        since, until = (datetime.fromisoformat(query[name]) for name in ("fromStartTime", "toStartTime"))
        found = [o for o in self.observations if since <= datetime.fromisoformat(o["startTime"]) < until]
        found.sort(key=lambda o: o["startTime"], reverse=True)
        first = int(query.get("cursor", 0))
        last = first + (self.page_size or int(query["limit"]))
        meta = {"cursor": str(last)} if last < len(found) else {}
        return {"data": found[first:last], "meta": meta}


@pytest.fixture(scope="session")
def langfuse_server():
    fake = FakeLangfuse()
    # The Langfuse client is a singleton, so it is pointed at the fake once for all tests.
    os.environ.update(
        LANGFUSE_PUBLIC_KEY="pk-test", LANGFUSE_SECRET_KEY="sk-test", LANGFUSE_BASE_URL=fake.url,
        LANGFUSE_TRACING_ENVIRONMENT="production", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1",
    )
    yield fake
    fake.server.shutdown()


@pytest.fixture
def langfuse(langfuse_server):
    from llm_monitoring import setup_tracing

    client = setup_tracing()
    client.flush()
    for name in ("observations", "scores", "requests", "failures"):
        getattr(langfuse_server, name).clear()
    langfuse_server.page_size = None
    langfuse_server.model_status = 200
    langfuse_server.flush = client.flush
    return langfuse_server
