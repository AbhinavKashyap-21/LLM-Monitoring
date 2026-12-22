import asyncio
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import anthropic
import httpx
import openai
import pytest
from anthropic.types import Usage
from openai.types import CompletionUsage

from llm_monitoring import RunFailure, anthropic_usage, monitored_run, openai_usage
from llm_monitoring.tracking import classify

REQUEST = httpx.Request("POST", "http://provider.test")


def api_error(module, name, status):
    return getattr(module, name)("no", response=httpx.Response(status, request=REQUEST), body=None)


@pytest.mark.parametrize("sdk", [openai, anthropic])
@pytest.mark.parametrize(
    ("name", "status", "category"),
    [
        ("RateLimitError", 429, "rate_limit"),
        ("AuthenticationError", 401, "auth"),
        ("PermissionDeniedError", 403, "auth"),
        ("BadRequestError", 400, "bad_request"),
        ("InternalServerError", 500, "provider_error"),
        ("NotFoundError", 404, "unknown"),
    ],
)
def test_real_provider_errors_are_classified(sdk, name, status, category):
    assert classify(api_error(sdk, name, status)) == category


@pytest.mark.parametrize("sdk", [openai, anthropic])
def test_a_provider_timeout_is_not_mistaken_for_its_parent_connection_error(sdk):
    assert classify(sdk.APITimeoutError(request=REQUEST)) == "timeout"
    assert classify(sdk.APIConnectionError(request=REQUEST)) == "provider_error"


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (TimeoutError(), "timeout"),
        (asyncio.TimeoutError(), "timeout"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (RunFailure("invalid_output", "empty"), "invalid_output"),
        (KeyError("x"), "unknown"),
        (KeyboardInterrupt(), "cancelled"),
        (asyncio.CancelledError(), "cancelled"),
        (SystemExit(1), "cancelled"),
    ],
)
def test_other_errors(error, category):
    assert classify(error) == category


def test_a_misspelled_category_is_rejected_at_once():
    with pytest.raises(ValueError, match="invalid_ouput"):
        RunFailure("invalid_ouput", "typo")


def only_run(fake):
    fake.flush()
    [root] = [o for o in fake.observations if o["isRootObservation"]]
    return root


def test_a_successful_run(langfuse):
    with monitored_run("answer", input="hi", user_id="u1", session_id="s1") as run:
        run.update(output="hello")
    root = only_run(langfuse)
    assert (root["traceName"], root["userId"], root["sessionId"], root["level"]) == ("answer", "u1", "s1", "DEFAULT")
    assert [(s["name"], s["value"]) for s in langfuse.scores] == [("run_success", 1)]


def test_a_failed_run_is_recorded_and_the_same_error_reaches_the_caller(langfuse):
    error = TimeoutError("took 30 s")
    with pytest.raises(TimeoutError) as caught:
        with monitored_run("answer"):
            raise error
    assert caught.value is error
    root = only_run(langfuse)
    assert (root["level"], root["statusMessage"]) == ("ERROR", "timeout: took 30 s")
    assert {s["name"]: s["value"] for s in langfuse.scores} == {"run_success": 0, "failure_category": "timeout"}


def test_an_error_without_a_message_still_says_what_it_was(langfuse):
    with pytest.raises(ZeroDivisionError):
        with monitored_run("answer"):
            raise ZeroDivisionError
    assert only_run(langfuse)["statusMessage"] == "unknown: ZeroDivisionError"


def test_a_huge_error_message_is_shortened(langfuse):
    with pytest.raises(ValueError):
        with monitored_run("answer"):
            raise ValueError("प्रॉम्प्ट " * 10_000)
    assert len(only_run(langfuse)["statusMessage"]) == 500


def test_a_cancelled_run_is_neither_a_success_nor_a_failure(langfuse):
    async def main():
        async def work():
            with monitored_run("answer"):
                await asyncio.sleep(60)

        task = asyncio.create_task(work())
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    root = only_run(langfuse)
    assert root["level"] == "WARNING"
    assert root["statusMessage"].startswith("cancelled:")
    assert langfuse.scores == []


def test_an_error_handled_inside_the_run_does_not_fail_it(langfuse):
    with monitored_run("answer"):
        try:
            raise TimeoutError
        except TimeoutError:
            pass
    assert only_run(langfuse)["level"] == "DEFAULT"


def test_concurrent_async_runs_do_not_mix(langfuse):
    async def one(number):
        with monitored_run("answer", user_id=f"u{number}") as run:
            await asyncio.sleep(0.01)
            with run.start_as_current_observation(name="step"):
                await asyncio.sleep(0.01)

    async def main():
        await asyncio.gather(*(one(number) for number in range(20)))

    asyncio.run(main())
    langfuse.flush()
    users = {}
    for observation in langfuse.observations:
        users.setdefault(observation["traceId"], []).append(observation["userId"])
    assert len(users) == 20
    assert all(len(group) == 2 and len(set(group)) == 1 for group in users.values())


def test_runs_in_threads_do_not_mix(langfuse):
    def one(number):
        with monitored_run("answer", user_id=f"u{number}"):
            pass

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, range(20)))
    langfuse.flush()
    assert len({o["traceId"] for o in langfuse.observations}) == 20


def test_input_that_cannot_be_turned_into_json_does_not_break_the_run(langfuse):
    circular = {}
    circular["self"] = circular
    with monitored_run("answer", input={"lock": object(), "bytes": b"\xff", "loop": circular}) as run:
        run.update(output=object())
    assert only_run(langfuse)["level"] == "DEFAULT"


@pytest.mark.parametrize(
    "environment",
    [
        pytest.param({}, id="no keys"),
        pytest.param(
            {"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk", "LANGFUSE_BASE_URL": "http://127.0.0.1:9",
             "LANGFUSE_TIMEOUT": "1"},
            id="Langfuse is down",
        ),
    ],
)
def test_the_application_keeps_working_without_langfuse(environment):
    # A separate process, because the Langfuse client is configured once per process.
    code = "from llm_monitoring import monitored_run\nwith monitored_run('answer'):\n    print('result')"
    # Windows cannot open a socket without SYSTEMROOT.
    needed = {name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ}
    done = subprocess.run([sys.executable, "-c", code], env={**needed, **environment}, capture_output=True, text=True, timeout=50)
    assert (done.returncode, done.stdout.strip()) == (0, "result"), done.stderr


def test_openai_buckets_do_not_overlap():
    usage = CompletionUsage(
        prompt_tokens=100, completion_tokens=20, total_tokens=120,
        prompt_tokens_details={"cached_tokens": 40}, completion_tokens_details={"reasoning_tokens": 5},
    )
    buckets = openai_usage(usage)
    assert buckets == {"input": 60, "input_cached_tokens": 40, "output": 15, "output_reasoning_tokens": 5}
    assert sum(buckets.values()) == usage.total_tokens


def test_openai_usage_without_details():
    usage = CompletionUsage(prompt_tokens=100, completion_tokens=20, total_tokens=120)
    assert sum(openai_usage(usage).values()) == 120


def test_anthropic_cache_tokens_are_added_and_not_subtracted():
    usage = Usage(input_tokens=10, output_tokens=5, cache_read_input_tokens=300, cache_creation_input_tokens=None)
    assert anthropic_usage(usage) == {
        "input": 10, "cache_read_input_tokens": 300, "cache_creation_input_tokens": 0, "output": 5,
    }
