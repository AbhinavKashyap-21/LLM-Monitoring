"""Dashboard settings, read from LLM_MONITORING_* environment variables."""
import math
import os
from dataclasses import dataclass, fields

SWITCH = {"true": True, "on": True, "yes": True, "1": True, "false": False, "off": False, "no": False, "0": False}


@dataclass(frozen=True)
class Settings:
    db: str = "data/llm-monitoring.db"
    sync_seconds: float = 60
    backfill_days: float = 30
    overlap_minutes: float = 120
    stale_minutes: float = 15
    retention_days: float = 90
    password: str = ""
    sign_in: bool = True
    run_budget_usd: float = 0.50
    daily_budget_usd: float = 50
    max_failure_rate: float = 0.05
    max_p95_seconds: float = 30
    min_runs: int = 20
    webhook_url: str = ""

    def __post_init__(self):
        for name in ("sync_seconds", "backfill_days", "overlap_minutes", "stale_minutes"):
            if getattr(self, name) <= 0:
                raise ValueError(f"LLM_MONITORING_{name.upper()} must be greater than 0")
        if self.retention_days < self.backfill_days:
            raise ValueError("LLM_MONITORING_RETENTION_DAYS must be at least LLM_MONITORING_BACKFILL_DAYS")

        if not self.password.isascii():
            raise ValueError("LLM_MONITORING_PASSWORD may only contain plain ASCII characters")

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        values = {}
        for field in fields(cls):
            name = f"LLM_MONITORING_{field.name.upper()}"
            text = env.get(name, "").strip()
            if text and field.type is bool:
                if text.lower() not in SWITCH:
                    raise ValueError(f"{name} must be true or false, not {text!r}")
                values[field.name] = SWITCH[text.lower()]
            elif text:
                try:
                    value = field.type(text)
                    if field.type is float and not math.isfinite(value):
                        raise ValueError
                except ValueError:
                    raise ValueError(f"{name} must be a number, not {text!r}") from None
                values[field.name] = value
        return cls(**values)
