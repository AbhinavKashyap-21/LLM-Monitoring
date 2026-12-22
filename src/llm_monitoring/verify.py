"""Checks the Langfuse connection from end to end with one invented run."""
import time

from langfuse.api.core import ApiError

from .tracking import monitored_run, setup_tracing

TEST_EMAIL = "test.person@example.com"


def verify_connection(source, base_url, wait_seconds=60):
    """Print each check, and return 0 if all passed or 1 at the first that failed."""
    started = time.time()
    try:
        source.fetch_page(started - 60, started)
    except ApiError as exc:
        if exc.status_code in (401, 403):
            print(
                "FAILED  Langfuse refused the keys. Copy both again from Project settings > API keys:"
                " on Langfuse Cloud the public key starts with pk-lf- and the secret key with sk-lf-."
                " Also check that LANGFUSE_BASE_URL is the region the project is in."
            )
        else:
            print(f"FAILED  Langfuse answered with HTTP {exc.status_code}")
        return 1
    except Exception as exc:
        print(f"FAILED  Langfuse could not be reached: {type(exc).__name__}")
        return 1
    print("ok      Langfuse accepted the keys")

    langfuse = setup_tracing()
    with monitored_run("verify-connection", input=f"Test from {TEST_EMAIL}") as run:
        with run.start_as_current_observation(
            name="invent-answer", as_type="generation", model="connection-test", input="Test",
            output="Test", usage_details={"input": 1, "output": 1}, cost_details={"total": 0.0},
        ):
            pass
        run.update(output="Test")
        run_id = run.trace_id
    langfuse.flush()

    while True:
        steps = [step for step in _recent_steps(source, started) if step.run_id == run_id]
        if len(steps) == 2:
            break
        if time.time() - started > wait_seconds:
            print(f"FAILED  Sent a test run, but found {len(steps)} of its 2 steps after {wait_seconds} seconds")
            return 1
        time.sleep(2)
    print("ok      A test run was sent and read back")

    root = source.read_input(run_id)
    if root is None or TEST_EMAIL in root:
        print("FAILED  The test email address was not removed. Call setup_tracing() before other Langfuse code")
        return 1
    print("ok      Personal data was removed before sending")
    print(f"        {base_url}/project/{steps[0].project_id}/traces/{run_id}")
    return 0


def _recent_steps(source, started):
    cursor = None
    while True:
        steps, cursor = source.fetch_page(started - 60, time.time() + 60, cursor)
        yield from steps
        if cursor is None:
            return
