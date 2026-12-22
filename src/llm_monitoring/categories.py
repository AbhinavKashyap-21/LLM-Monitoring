"""Failure categories shared by the tracking module, which writes them, and the dashboard."""

CATEGORIES = (
    "timeout",
    "rate_limit",
    "auth",
    "bad_request",
    "provider_error",
    "invalid_output",
    "incomplete",
    "unknown",
)
CANCELLED = "cancelled"


def format_message(category, detail):
    return f"{category}: {detail}"[:500]


def parse_message(message):
    """Return the category at the start of a status message, or "unknown"."""
    category = (message or "").split(":", 1)[0].strip()
    return category if category in CATEGORIES or category == CANCELLED else "unknown"


def message_detail(message):
    """Return the status message without the category at its start."""
    category, separator, detail = (message or "").partition(":")
    known = category.strip() in CATEGORIES or category.strip() == CANCELLED
    return detail.strip() if separator and known else message
