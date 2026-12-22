"""Phase 3a: turns the steps of one Langfuse trace into one run. No network or database access."""
from dataclasses import dataclass

from .categories import CANCELLED, parse_message

MODEL_CALL_TYPES = ("GENERATION", "EMBEDDING")


@dataclass(frozen=True)
class Step:
    """One Langfuse observation. Times are Unix seconds, cost is USD or None when unknown."""

    id: str
    run_id: str
    start: float
    end: float | None = None
    parent_id: str | None = None
    is_root: bool = False
    type: str = "SPAN"
    name: str = ""
    level: str = "DEFAULT"
    message: str | None = None
    model: str | None = None
    tokens: int = 0
    cost: float | None = None
    first_token_seconds: float | None = None
    workflow: str | None = None
    environment: str = "default"
    user_id: str | None = None
    session_id: str | None = None
    project_id: str | None = None

    @property
    def is_model_call(self):
        return self.type in MODEL_CALL_TYPES

    @property
    def is_uncosted(self):
        """True for a model call that succeeded but whose cost Langfuse could not work out."""
        return self.is_model_call and self.level != "ERROR" and self.cost is None


@dataclass(frozen=True)
class Run:
    id: str
    workflow: str
    environment: str
    user_id: str | None
    session_id: str | None
    project_id: str | None
    start: float
    end: float | None  # None until the root step has finished
    last_activity: float
    cost: float
    tokens: int
    model_calls: int
    failed_calls: int
    uncosted_calls: int
    level: str
    message: str | None

    @property
    def latency(self):
        return None if self.end is None else max(0.0, self.end - self.start)

    def outcome(self, now, stale_seconds):
        """Return (status, failure category or None)."""
        if self.end is None:
            if now - self.last_activity > stale_seconds:
                return "failed", "incomplete"
            return "running", None
        category = parse_message(self.message)
        if category == CANCELLED and self.level in ("WARNING", "ERROR"):
            return "cancelled", None
        if self.level == "ERROR":
            return "failed", category
        return "succeeded", None


def build_run(steps):
    """Summarise all steps of one run. The order of the steps does not matter."""
    if not steps:
        raise ValueError("A run needs at least one step")
    steps = sorted(steps, key=lambda s: (s.start, s.id))
    roots = [s for s in steps if s.is_root]
    root = roots[0] if roots else None
    first = root or steps[0]

    def first_value(field):
        values = (getattr(s, field) for s in [first, *steps])
        return next((v for v in values if v), None)

    calls = [s for s in steps if s.is_model_call]
    return Run(
        id=first.run_id,
        workflow=first_value("workflow") or (root.name if root else "") or "unnamed",
        environment=first.environment,
        user_id=first_value("user_id"),
        session_id=first_value("session_id"),
        project_id=first_value("project_id"),
        start=first.start,
        end=root.end if root else None,
        last_activity=max(s.end if s.end is not None else s.start for s in steps),
        cost=sum(s.cost or 0 for s in calls),
        tokens=sum(s.tokens for s in calls),
        model_calls=len(calls),
        failed_calls=sum(s.level == "ERROR" for s in calls),
        uncosted_calls=sum(s.is_uncosted for s in calls),
        level=root.level if root else "DEFAULT",
        message=root.message if root else None,
    )
