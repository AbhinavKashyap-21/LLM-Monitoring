"""Phase 2a: reads steps from Langfuse's Observations API v2."""
import time
from datetime import datetime, timezone

from langfuse.api import LangfuseAPI

from .runs import Step

# No "io" or "metadata": prompts and answers stay in Langfuse.
FIELDS = "basic,model,usage,metrics,trace_context"
PAGE_SIZE = 1000


def _seconds(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _tokens(usage):
    usage = {key: value or 0 for key, value in (usage or {}).items()}
    # "total" is the sum of the other buckets, so adding it as well would double the count.
    return usage["total"] if usage.get("total") else sum(usage.values())


def _cost(observation):
    """Return the cost in USD, or None when Langfuse had no usage or no price to work with."""
    if observation.total_cost:
        return observation.total_cost
    # A price of zero is a real price: Langfuse then lists the zero in the cost details.
    return 0.0 if observation.cost_details else None


def to_step(observation):
    """Convert an API observation, or return None for one that is not part of a user's run."""
    environment = observation.environment or "default"
    # Langfuse records its own evaluators under reserved "langfuse-" environments.
    if not observation.trace_id or environment.startswith("langfuse"):
        return None
    return Step(
        id=observation.id,
        run_id=observation.trace_id,
        parent_id=observation.parent_observation_id,
        is_root=bool(observation.is_root_observation),
        type=observation.type,
        name=observation.name or "",
        start=_seconds(observation.start_time),
        end=_seconds(observation.end_time),
        level=getattr(observation.level, "value", observation.level) or "DEFAULT",
        message=(observation.status_message or "")[:500] or None,
        model=observation.model,
        tokens=_tokens(observation.usage_details),
        cost=_cost(observation),
        first_token_seconds=observation.time_to_first_token,
        workflow=observation.trace_name,
        environment=environment,
        user_id=observation.user_id,
        session_id=observation.session_id,
        project_id=observation.project_id,
    )


class LangfuseSource:
    def __init__(self, public_key, secret_key, base_url):
        self._api = LangfuseAPI(
            base_url=base_url,
            username=public_key,
            password=secret_key,
            x_langfuse_public_key=public_key,
        )

    def fetch_page(self, since, until, cursor=None):
        """Return (steps, next cursor or None) for steps that started in [since, until)."""
        response = self._api.observations.get_many(
            fields=FIELDS,
            limit=PAGE_SIZE,
            cursor=cursor,
            from_start_time=datetime.fromtimestamp(since, timezone.utc),
            to_start_time=datetime.fromtimestamp(until, timezone.utc),
            # The client waits as long as a Retry-After header asks, then retries.
            request_options={"max_retries": 5, "timeout_in_seconds": 30},
        )
        steps = [step for step in map(to_step, response.data) if step]
        return steps, response.meta.cursor or None

    def read_input(self, run_id):
        """Return the input text of a run's root step. Only the connection check uses this."""
        response = self._api.observations.get_many(
            fields="io", trace_id=run_id, is_root_observation=True, limit=1,
            from_start_time=datetime.fromtimestamp(time.time() - 3600, timezone.utc),
        )
        return str(response.data[0].input) if response.data else None
