"""Contract every registered source must meet, checked through run_extraction.

A total failure, a partial failure and a legitimately empty answer are three
different outcomes. Only the first one is an error: it reaches the error metric
once and the circuit breaker. The other two reach neither.

A source that does not meet a case yet is listed below as a strict xfail, one
per line, so adding one shows up in the diff. Fixing the source turns the xfail
into a failure until its line is deleted.
"""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest
import respx

from src.core.metrics import extractor_errors_total
from src.extractors import EXTRACTOR_REGISTRY, load_extractor
from src.pipeline.circuit_breaker import CircuitBreaker
from src.pipeline.stages.extract import run_extraction

_DEBT = "known debt, issue #77: fix the source, then delete this xfail line"
_EMPTY_FEED = '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title></channel></rss>'
_EMPTY_PAGE = "<html><body></body></html>"

# What each source answers when it works and has nothing new.
EMPTY_ANSWERS: dict[str, httpx.Response] = {
    "arxiv": httpx.Response(200, text=_EMPTY_FEED),
    "github": httpx.Response(200, text=_EMPTY_PAGE),
    "github_search": httpx.Response(200, json={"items": []}),
    "hackernews": httpx.Response(200, json={"hits": []}),
    "hackernews_leading": httpx.Response(200, json={"hits": []}),
    "huggingface": httpx.Response(200, json=[]),
    "reddit": httpx.Response(200, json={"data": {"children": []}}),
    "rss": httpx.Response(200, text=_EMPTY_FEED),
    "webscraper": httpx.Response(200, text=_EMPTY_PAGE),
}

# Sources that make one request per run: for them a failed request is a total failure.
SINGLE_REQUEST = {"github"}

TOTAL_FAILURE = [
    pytest.param("arxiv", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    "github",
    "github_search",
    pytest.param("hackernews", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    pytest.param("hackernews_leading", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    "huggingface",
    pytest.param("reddit", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    pytest.param("rss", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    pytest.param("webscraper", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
]

EMPTY_ANSWER = [
    pytest.param("arxiv", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    "github",
    "github_search",
    pytest.param("hackernews", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    "hackernews_leading",
    "huggingface",
    pytest.param("reddit", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    pytest.param("rss", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    "webscraper",
]

PARTIAL_FAILURE = [
    pytest.param("arxiv", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    "github_search",
    pytest.param("hackernews", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    "hackernews_leading",
    "huggingface",
    pytest.param("reddit", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    pytest.param("rss", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
    pytest.param("webscraper", marks=pytest.mark.xfail(strict=True, reason=_DEBT)),
]

OUTAGES = {
    "network-down": {"side_effect": httpx.ConnectError("down")},
    "http-500": {"return_value": httpx.Response(500)},
}


@pytest.fixture(autouse=True)
def _no_dns():
    """safe_get resolves the host before connecting; respx only mocks the HTTP."""

    async def _pin(_url: str) -> str:
        return "203.0.113.5"

    with patch("src.core.ssrf.assert_safe_url", _pin):
        yield


async def _run(source: str) -> tuple[list, float, CircuitBreaker]:
    counter = extractor_errors_total.labels(source=source)._value
    breaker = CircuitBreaker(threshold=1, cooldown_seconds=60)
    before = counter.get()
    items = await run_extraction([load_extractor(source)()], 24, circuit_breaker=breaker)
    return items, counter.get() - before, breaker


def _sources(case: list) -> set[str]:
    return {getattr(param, "values", (param,))[0] for param in case}


def test_every_registered_source_is_under_contract():
    registered = set(EXTRACTOR_REGISTRY)
    for name, case, exempt in [
        ("TOTAL_FAILURE", TOTAL_FAILURE, set()),
        ("EMPTY_ANSWER", EMPTY_ANSWER, set()),
        ("PARTIAL_FAILURE", PARTIAL_FAILURE, SINGLE_REQUEST),
    ]:
        assert _sources(case) == registered - exempt, (
            f"{name} does not match EXTRACTOR_REGISTRY. A new source goes in the three lists "
            "(or in SINGLE_REQUEST if it makes one request per run) and in EMPTY_ANSWERS."
        )
    assert set(EMPTY_ANSWERS) == registered, "EMPTY_ANSWERS does not match EXTRACTOR_REGISTRY."


@pytest.mark.parametrize("source", TOTAL_FAILURE)
@pytest.mark.parametrize("outage", OUTAGES)
@respx.mock
async def test_total_failure_counts_once_and_trips_the_breaker(source, outage):
    respx.route().mock(**OUTAGES[outage])

    items, errors, breaker = await _run(source)

    assert items == []
    assert errors == 1, (
        f"{source}: every request failed and extractor_errors_total moved by {errors}, not 1. "
        "extract() must raise when all its requests fail and leave the counter alone: "
        "run_extraction counts the exception once."
    )
    assert breaker.is_open(source), (
        f"{source}: every request failed and the circuit breaker never heard of it. "
        "extract() returned a list; it must raise when all its requests fail."
    )


@pytest.mark.parametrize("source", EMPTY_ANSWER)
@respx.mock
async def test_empty_answer_is_not_a_failure(source):
    respx.route().mock(return_value=EMPTY_ANSWERS[source])

    items, errors, breaker = await _run(source)

    assert items == []
    assert errors == 0, (
        f"{source}: the source answered with nothing new and extractor_errors_total moved by "
        f"{errors}. An empty result is not an error: extract() must not count it."
    )
    assert not breaker.is_open(source), f"{source}: an empty answer tripped the circuit breaker."


@pytest.mark.parametrize("source", PARTIAL_FAILURE)
@respx.mock
async def test_partial_failure_is_not_a_total_failure(source):
    def first_fails(request: httpx.Request) -> httpx.Response:
        if route.call_count == 0:
            raise httpx.ConnectError("down", request=request)
        return EMPTY_ANSWERS[source]

    route = respx.route().mock(side_effect=first_fails)

    items, errors, breaker = await _run(source)

    assert route.call_count > 1, (
        f"{source} stopped after one failed request. Either it gives up at the first failure "
        "(it must go on and only raise when every request fails) or it makes a single request "
        "per run (then move it to SINGLE_REQUEST)."
    )
    assert items == []
    assert errors == 0, (
        f"{source}: one request failed, the rest answered, and extractor_errors_total moved by "
        f"{errors}. extract() must only raise when every request fails, and never count."
    )
    assert not breaker.is_open(source), f"{source}: one failed request tripped the breaker."
