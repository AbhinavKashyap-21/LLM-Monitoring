import pytest
from conftest import NOW

from llm_monitoring.source import LangfuseSource


@pytest.fixture
def source(langfuse):
    return LangfuseSource("pk-test", "sk-test", langfuse.url)


def observation(**fields):
    return {
        "id": "o1", "traceId": "t1", "projectId": "p1", "startTime": "2026-12-22T11:59:00.250Z",
        "endTime": "2026-12-22T11:59:02.750Z", "parentObservationId": None, "isRootObservation": True,
        "type": "GENERATION", "level": "DEFAULT", "environment": "production", **fields,
    }


def fetch(langfuse, source, **fields):
    langfuse.observations.append(observation(**fields))
    steps, cursor = source.fetch_page(NOW - 3600, NOW)
    assert cursor is None
    return steps


def test_times_keep_their_milliseconds(langfuse, source):
    [step] = fetch(langfuse, source)
    assert (step.start, step.end) == (NOW - 59.75, NOW - 57.25)


def test_a_time_with_an_offset_is_the_same_moment(langfuse, source):
    [step] = fetch(langfuse, source, startTime="2026-12-22T17:29:00.250+05:30")
    assert step.start == NOW - 59.75


@pytest.mark.parametrize(
    ("fields", "cost"),
    [
        ({"totalCost": 0.25, "costDetails": {"total": 0.25}}, 0.25),
        ({"totalCost": 0, "costDetails": {"input": 0, "total": 0}}, 0.0),
        ({"totalCost": 0, "costDetails": {}}, None),
        ({"totalCost": None}, None),
        ({}, None),
    ],
)
def test_a_missing_price_is_not_the_same_as_a_price_of_zero(langfuse, source, fields, cost):
    [step] = fetch(langfuse, source, **fields)
    assert step.cost == cost
    assert step.is_uncosted == (cost is None)


@pytest.mark.parametrize(
    ("usage", "tokens"),
    [({"input": 10, "output": 5, "total": 15}, 15), ({"input": 10, "output": 5}, 15), ({}, 0), (None, 0)],
)
def test_the_total_is_not_added_to_its_own_parts(langfuse, source, usage, tokens):
    [step] = fetch(langfuse, source, usageDetails=usage)
    assert step.tokens == tokens


def test_langfuse_evaluators_are_not_runs(langfuse, source):
    assert fetch(langfuse, source, environment="langfuse-llm-as-a-judge") == []


def test_prompts_and_answers_are_never_requested(langfuse, source):
    source.fetch_page(NOW - 60, NOW)
    _, query = langfuse.requests[-1]
    assert not {"io", "metadata"} & set(query["fields"].split(","))


def test_pages_are_followed_and_a_rate_limit_is_waited_out(langfuse, source):
    langfuse.observations += [observation(id=f"o{n}") for n in range(5)]
    langfuse.page_size = 2
    langfuse.failures += [429, 503]
    ids, cursor = [], None
    while True:
        steps, cursor = source.fetch_page(NOW - 3600, NOW, cursor)
        ids += [step.id for step in steps]
        if cursor is None:
            break
    assert sorted(ids) == [f"o{n}" for n in range(5)]


def test_wrong_keys_are_reported_and_not_retried(langfuse, source):
    langfuse.failures += [401]
    with pytest.raises(Exception, match="401"):
        source.fetch_page(NOW - 60, NOW)
    assert len(langfuse.requests) == 1
