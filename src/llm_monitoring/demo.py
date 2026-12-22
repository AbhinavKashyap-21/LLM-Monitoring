"""Invented runs for trying the dashboard without a Langfuse account."""
import random

from .categories import format_message
from .runs import Step

DAY = 86400
# name, runs per day, model calls, usual seconds per call, usual USD per call
WORKFLOWS = [
    ("support-answer", 40, 2, 2.2, 0.006),
    ("document-summary", 18, 3, 5.5, 0.031),
    ("research-agent", 7, 8, 4.0, 0.034),
]
FAILURES = [
    ("rate_limit", "HTTP 429 from the provider"),
    ("timeout", "The provider did not answer in time"),
    ("invalid_output", "The answer was not valid JSON"),
    ("provider_error", "HTTP 503 from the provider"),
    ("bad_request", "The prompt is longer than the model allows"),
]


def demo_steps(now, days=30, seed=7):
    """Return the steps of about 65 runs a day. The same arguments give the same steps."""
    rng = random.Random(seed)
    incident = now - 3.4 * DAY  # six hours of provider trouble
    steps = []
    number = 0
    for workflow, per_day, calls, seconds, usd in WORKFLOWS:
        for _ in range(per_day * days):
            number += 1
            start = now - rng.random() * days * DAY
            troubled = incident < start < incident + DAY / 4
            steps += _run(rng, number, workflow, calls, seconds, usd, start, now, troubled)
    return steps


def _run(rng, number, workflow, calls, seconds, usd, start, now, troubled):
    run_id = f"{number:032x}"
    common = {
        "run_id": run_id,
        "workflow": workflow,
        "environment": "staging" if rng.random() < 0.12 else "production",
        "user_id": f"user-{rng.randint(1, 40)}",
        "session_id": f"session-{rng.randint(1, 600)}",
    }
    root_id = f"{run_id}-root"
    fails = rng.random() < (0.45 if troubled else 0.03)
    category, detail = rng.choice(FAILURES[:2] + FAILURES[3:4] if troubled else FAILURES)
    calls = max(1, calls + rng.randint(-1, 2))
    clock = start + 0.05

    steps = [
        Step(f"{run_id}-search", start=clock, end=clock + 0.3, parent_id=root_id, type="RETRIEVER",
             name="find-documents", **common)
    ]
    clock += 0.35
    for index in range(calls):
        length = seconds * rng.lognormvariate(0, 0.45) * (2.5 if troubled else 1)
        broken = fails and index == calls - 1 and category != "invalid_output"
        cost = usd * rng.lognormvariate(0, 0.6)
        steps.append(
            Step(f"{run_id}-call-{index}", start=clock, end=clock + length, parent_id=root_id,
                 type="GENERATION", name=f"model-call-{index + 1}",
                 model="small-model" if workflow == "support-answer" else "large-model",
                 level="ERROR" if broken else "DEFAULT", message=detail if broken else None,
                 tokens=0 if broken else int(cost * 200_000),
                 # One in a hundred calls comes back without usage, as unconfigured streaming does.
                 cost=0.0 if broken else None if rng.random() < 0.01 else cost,
                 first_token_seconds=None if broken else length * 0.2, **common)
        )
        clock += length + 0.02

    level, message = "DEFAULT", None
    if fails:
        level, message = "ERROR", format_message(category, detail)
    elif rng.random() < 0.015:
        level, message = "WARNING", "cancelled: the user closed the page"
    if rng.random() > 0.004:  # a few processes die before they report the root step
        steps.append(
            Step(root_id, start=start, end=clock, is_root=True, type="AGENT", name=workflow,
                 level=level, message=message, **common)
        )
    # Steps that have not ended yet have not been sent.
    return [step for step in steps if step.end <= now]
