"""Removes personal data and keys from traces before they leave the application.

Langfuse's own masking hook covers span attributes only. Error texts also travel in the span's
status and events, and providers quote prompts in them, so this works on the whole span.
"""
import json
import re

from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter
from opentelemetry.trace import Status

# Figures and fixed words. A token count must never be mistaken for a phone number.
_KEEP = (
    "langfuse.observation.usage_details",
    "langfuse.observation.cost_details",
    "langfuse.observation.completion_start_time",
    "langfuse.observation.type",
    "langfuse.observation.level",
    "langfuse.observation.model.",
    "langfuse.environment",
)
_PATTERNS = (
    ("[key]", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}|\bAKIA[A-Z0-9]{16}\b|\bAIza[A-Za-z0-9_-]{30,}")),
    ("Bearer [key]", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}", re.I)),
    ("[email]", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    # International numbers, and Indian mobile numbers written without a country code
    ("[phone]", re.compile(r"(?<![\w+])\+\d(?:[ ().-]{0,2}\d){7,14}(?!\d)|(?<![\w.-])[6-9]\d{4}[ -]?\d{5}(?![\w-])")),
)
_CARD = re.compile(r"(?<![\w.-])\d(?:[ -]?\d){12,18}(?![\w-])")


def _is_card(text):
    """The Luhn check, which every payment card number passes."""
    digits = [int(character) for character in reversed(text) if character.isdigit()]
    return sum(d if i % 2 == 0 else sum(divmod(2 * d, 10)) for i, d in enumerate(digits)) % 10 == 0


def redact(text):
    """Replace email addresses, phone numbers, card numbers and keys in a text or JSON text."""
    if text[:1] in '{["':
        # Decoded first: in JSON the text "\nbob@example.com" hides the start of the address.
        try:
            return json.dumps(_redact_json(json.loads(text)), ensure_ascii=False)
        except (ValueError, RecursionError):
            pass
    text = _CARD.sub(lambda match: "[card]" if _is_card(match[0]) else match[0], text)
    for replacement, pattern in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _redact_json(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_redact_json(item) for item in value]
    if isinstance(value, dict):
        return {redact(key): _redact_json(item) for key, item in value.items()}
    return value


def _redact_attributes(attributes, clean):
    result = {}
    for key, value in (attributes or {}).items():
        if isinstance(value, str) and not key.startswith(_KEEP):
            value = clean(value)
        elif isinstance(value, (list, tuple)):
            value = [clean(item) if isinstance(item, str) else item for item in value]
        result[key] = value
    return result


class RedactingExporter(SpanExporter):
    """Cleans every span, then hands it to the real exporter.

    If cleaning fails, the exception reaches OpenTelemetry, which drops the batch: nothing is
    sent rather than something unclean.
    """

    def __init__(self, exporter, clean=redact):
        self._exporter = exporter
        self._clean = clean

    def export(self, spans):
        return self._exporter.export([self._redact_span(span) for span in spans])

    def _redact_span(self, span):
        clean = self._clean
        description = span.status.description
        return ReadableSpan(
            name=span.name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=_redact_attributes(span.attributes, clean),
            events=[Event(e.name, _redact_attributes(e.attributes, clean), e.timestamp) for e in span.events],
            links=span.links,
            kind=span.kind,
            status=Status(span.status.status_code, clean(description) if description else None),
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )

    def shutdown(self):
        self._exporter.shutdown()

    def force_flush(self, timeout_millis=30000):
        return self._exporter.force_flush(timeout_millis)
