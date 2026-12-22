"""Phase 1: records each workflow run in Langfuse with its cost, latency and outcome.

Needs LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY and LANGFUSE_BASE_URL in the environment.
Without them the monitored code still runs, but nothing is recorded.
"""
import os
import threading
from base64 import b64encode
from contextlib import contextmanager

from langfuse import Langfuse, propagate_attributes
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

from .categories import CANCELLED, CATEGORIES, format_message
from .redaction import RedactingExporter, redact

# Exception class names from the OpenAI and Anthropic SDKs, httpx and Python itself.
_CATEGORY_BY_EXCEPTION = {
    "APITimeoutError": "timeout",
    "TimeoutError": "timeout",
    "TimeoutException": "timeout",
    "RateLimitError": "rate_limit",
    "AuthenticationError": "auth",
    "PermissionDeniedError": "auth",
    "BadRequestError": "bad_request",
    "APIConnectionError": "provider_error",
    "InternalServerError": "provider_error",
}


_lock = threading.Lock()
_client = None


def setup_tracing(clean=redact):
    """Create the Langfuse client that removes personal data, and return it.

    Call it once when the application starts, after loading .env and before any other Langfuse
    call: Langfuse keeps the first client it creates. `clean` takes and returns a text; pass your
    own to add rules. Later calls return the same client.
    """
    global _client
    with _lock:
        if _client is None:
            public_key = os.environ.get("LANGFUSE_PUBLIC_KEY")
            secret_key = os.environ.get("LANGFUSE_SECRET_KEY")
            exporter = None
            if public_key and secret_key:
                base_url = os.environ.get("LANGFUSE_BASE_URL") or "https://cloud.langfuse.com"
                login = b64encode(f"{public_key}:{secret_key}".encode()).decode()
                exporter = RedactingExporter(
                    OTLPSpanExporter(
                        endpoint=f"{base_url.rstrip('/')}/api/public/otel/v1/traces",
                        # Version 4 makes new traces readable at once instead of after minutes.
                        headers={"Authorization": f"Basic {login}", "x-langfuse-ingestion-version": "4"},
                        timeout=int(os.environ.get("LANGFUSE_TIMEOUT") or 5),
                    ),
                    clean,
                )
            _client = Langfuse(span_exporter=exporter)
        return _client


class RunFailure(Exception):
    """Raise inside a run that ends without a usable result, naming the failure category."""

    def __init__(self, category, message):
        if category not in CATEGORIES:
            raise ValueError(f"Unknown failure category {category!r}; use one of {CATEGORIES}")
        super().__init__(message)
        self.category = category


def classify(exc):
    if isinstance(exc, RunFailure):
        return exc.category
    if not isinstance(exc, Exception):  # KeyboardInterrupt, asyncio.CancelledError, SystemExit
        return CANCELLED
    # The most specific class wins: APITimeoutError is also an APIConnectionError.
    for cls in type(exc).__mro__:
        if cls.__name__ in _CATEGORY_BY_EXCEPTION:
            return _CATEGORY_BY_EXCEPTION[cls.__name__]
    return "unknown"


@contextmanager
def monitored_run(workflow, *, input=None, user_id=None, session_id=None, tags=None, metadata=None):
    """Wrap one run. Everything traced inside the block belongs to it.

    Use it in sync and async code alike. Exceptions are recorded and then raised unchanged.
    """
    langfuse = setup_tracing()
    with propagate_attributes(
        trace_name=workflow, user_id=user_id, session_id=session_id, tags=tags, metadata=metadata
    ):
        with langfuse.start_as_current_observation(name=workflow, as_type="agent", input=input) as run:
            try:
                yield run
            except BaseException as exc:
                category = classify(exc)
                message = format_message(category, str(exc) or type(exc).__name__)
                if category == CANCELLED:
                    run.update(level="WARNING", status_message=message)
                else:
                    run.update(level="ERROR", status_message=message)
                    # Scores drive the alerts inside Langfuse, which cannot divide two counts.
                    run.score_trace(name="run_success", value=0, data_type="BOOLEAN")
                    run.score_trace(name="failure_category", value=category, data_type="CATEGORICAL")
                raise
            run.score_trace(name="run_success", value=1, data_type="BOOLEAN")
