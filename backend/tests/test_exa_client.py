"""Exa adapter on the official ``exa-py`` SDK: request shape, parsing, errors.

These tests never contact Exa. ``AsyncExa`` builds its own ``httpx.AsyncClient``
and offers no way to pass one, so for the test only the ``httpx.AsyncClient``
the SDK constructs is given an ``httpx.MockTransport``. The SDK's real request
building, response parsing, and error handling all run.
"""

import asyncio
import json
import logging
import subprocess
import sys
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from exa_py import ExaWarning

from app.infrastructure.web.exa_client import ExaWebClient
from app.module.agent.domain.tool_catalog import tool_definitions
from app.module.web_research.exception.domain_error import (
    WebProviderAuthenticationError,
    WebProviderError,
)

KEY = "exa-row-key-0123456789"
BASE_URL = "https://exa.example.invalid"
PAGE = "https://example.com/final"

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def exa_transport(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], list[httpx.Request]]:
    """Route the SDK's own httpx client through ``handler``; return the requests."""
    real_client = httpx.AsyncClient

    def install(handler: Handler) -> list[httpx.Request]:
        requests: list[httpx.Request] = []

        def recording(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        def client_with_mock_transport(**kwargs: Any) -> httpx.AsyncClient:
            return real_client(transport=httpx.MockTransport(recording), **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", client_with_mock_transport)
        return requests

    return install


def _client(timeout_seconds: float = 25.0) -> ExaWebClient:
    return ExaWebClient(api_key=KEY, base_url=BASE_URL, timeout_seconds=timeout_seconds)


def _search(client: ExaWebClient, *, max_results: int = 5, objective: str = "") -> Any:
    return asyncio.run(
        client.search(
            "latest battery recycling policy",
            max_results=max_results,
            search_depth="basic",
            include_domains=["https://Example.com/News"],
            exclude_domains=[],
            objective=objective,
        )
    )


def _fetch(client: ExaWebClient, max_chars: int = 2_000_000) -> Any:
    return asyncio.run(client.fetch("https://example.com/original", max_chars=max_chars))


def test_search_sends_the_recommended_payload_with_the_row_key_only(
    exa_transport: Callable[[Handler], list[httpx.Request]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EXA_API_KEY", "exa-ambient-env-key")
    monkeypatch.setenv("EXA_BASE_URL", "https://ambient.example.invalid")
    requests = exa_transport(
        lambda request: httpx.Response(
            200,
            json={
                "requestId": "req-1",
                "results": [
                    {
                        "id": "1",
                        "title": "Primary source",
                        "url": "https://example.com/source",
                        "highlights": ["First passage.", "Second passage."],
                        "score": 0.91,
                    },
                    {
                        "id": "2",
                        "title": "No content",
                        "url": "https://example.com/empty",
                        "highlights": [],
                    },
                    {
                        "id": "3",
                        "title": "Unsafe",
                        "url": "javascript:alert(1)",
                        "highlights": ["ignored"],
                    },
                ],
            },
        )
    )

    response = _search(
        _client(timeout_seconds=9.0),
        objective="Prefer official EU sources; pull the effective dates.",
    )

    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == f"{BASE_URL}/search"
    assert json.loads(request.content) == {
        "query": "latest battery recycling policy",
        "type": "auto",
        "contents": {"highlights": True},
        "numResults": 5,
        "objective": "Prefer official EU sources; pull the effective dates.",
        "includeDomains": ["example.com/news"],
    }
    assert request.headers["x-api-key"] == KEY
    # Every header on the wire: httpx's defaults plus the SDK's three.
    assert {name.lower() for name in request.headers} == {
        "host",
        "accept",
        "accept-encoding",
        "connection",
        "user-agent",
        "x-api-key",
        "content-type",
        "content-length",
    }
    assert request.headers["user-agent"].startswith("exa-py/")
    assert "authorization" not in request.headers
    assert "ambient" not in json.dumps(dict(request.headers))
    assert request.extensions["timeout"] == httpx.Timeout(9.0).as_dict()
    assert [hit.url for hit in response.results] == [
        "https://example.com/source",
        "https://example.com/empty",
    ]
    assert response.results[0].content == "First passage.\n\nSecond passage."
    assert response.results[0].score == 0.91
    assert response.results[1].content == ""
    assert response.results[1].score is None
    assert response.truncated is False


def test_search_omits_the_default_result_count_and_empty_objective(
    exa_transport: Callable[[Handler], list[httpx.Request]],
) -> None:
    requests = exa_transport(lambda request: httpx.Response(200, json={"results": []}))

    _search(_client(), max_results=10)

    payload = json.loads(requests[0].content)
    assert "numResults" not in payload
    assert "objective" not in payload


def test_search_marks_provider_truncation_only_when_over_limit(
    exa_transport: Callable[[Handler], list[httpx.Request]],
) -> None:
    result = {"id": "a", "url": "https://example.com/a", "highlights": ["x"]}
    exa_transport(lambda request: httpx.Response(200, json={"results": [result] * 3}))

    response = _search(_client(), max_results=2)

    assert response.truncated is True
    assert len(response.results) == 2


def test_contents_bounds_the_text_with_the_service_limit(
    exa_transport: Callable[[Handler], list[httpx.Request]],
) -> None:
    requests = exa_transport(
        lambda request: httpx.Response(
            200,
            json={
                "results": [{"id": PAGE, "url": PAGE, "text": "# Article\n\nBody text."}],
                "statuses": [{"id": PAGE, "status": "success", "source": "crawled"}],
            },
        )
    )

    response = _fetch(_client(), max_chars=2_000_000)

    assert str(requests[0].url) == f"{BASE_URL}/contents"
    assert json.loads(requests[0].content) == {
        "urls": ["https://example.com/original"],
        "text": {"verbosity": "full", "maxCharacters": 2_000_000},
        "maxAgeHours": 0,
        "livecrawlTimeout": 15_000,
    }
    assert response.content == "# Article\n\nBody text."
    assert response.url == PAGE
    assert response.truncated is False


def test_contents_reaching_the_limit_is_marked_truncated(
    exa_transport: Callable[[Handler], list[httpx.Request]],
) -> None:
    exa_transport(
        lambda request: httpx.Response(
            200, json={"results": [{"id": PAGE, "url": PAGE, "text": "x" * 50}]}
        )
    )

    assert _fetch(_client(), max_chars=50).truncated is True


def test_contents_surfaces_object_status_error(
    exa_transport: Callable[[Handler], list[httpx.Request]],
) -> None:
    exa_transport(
        lambda request: httpx.Response(
            200,
            json={
                "results": [],
                "statuses": [
                    {
                        "id": "https://example.com/original",
                        "status": "error",
                        "error": {"tag": "CRAWL_TIMEOUT", "httpStatusCode": 504},
                    }
                ],
            },
        )
    )

    with pytest.raises(WebProviderError, match=r"CRAWL_TIMEOUT \(HTTP 504\)"):
        _fetch(_client())


@pytest.mark.parametrize("status", [401, 403])
def test_auth_statuses_map_to_the_authentication_error(
    status: int,
    exa_transport: Callable[[Handler], list[httpx.Request]],
) -> None:
    exa_transport(lambda request: httpx.Response(status, text=f"bad key {KEY}"))

    with pytest.raises(WebProviderAuthenticationError) as caught:
        _search(_client())
    assert str(caught.value) == f"The exa provider rejected the API key (HTTP {status})."


@pytest.mark.parametrize("status", [400, 429, 500])
def test_other_error_statuses_carry_the_redacted_body_snippet(
    status: int,
    exa_transport: Callable[[Handler], list[httpx.Request]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    exa_transport(
        lambda request: httpx.Response(status, text=f"quota\n  exceeded for {KEY}" + "!" * 400)
    )
    caplog.set_level(logging.DEBUG, logger="app.infrastructure.web.exa_client")

    with pytest.raises(WebProviderError) as caught:
        _fetch(_client())

    detail = str(caught.value)
    assert detail.startswith(f"The web provider failed: HTTP {status}: quota exceeded for ***")
    assert len(detail) == len(f"The web provider failed: HTTP {status}: ") + 300
    assert KEY not in caplog.text
    assert BASE_URL not in caplog.text
    assert "example.com/original" not in caplog.text


def test_a_redirect_is_not_followed(
    exa_transport: Callable[[Handler], list[httpx.Request]],
) -> None:
    requests = exa_transport(
        lambda request: httpx.Response(302, headers={"location": "https://elsewhere.invalid/"})
    )

    # As on develop, a 3xx is not an error status: its empty body is simply
    # not JSON. What matters is that the Location is never requested.
    with pytest.raises(WebProviderError, match="malformed JSON response"):
        _search(_client())
    assert len(requests) == 1


def test_timeouts_and_transport_errors_use_fixed_messages_without_retry(
    exa_transport: Callable[[Handler], list[httpx.Request]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timed out reading {request.url}", request=request)

    caplog.set_level(logging.DEBUG, logger="app.infrastructure.web.exa_client")
    requests = exa_transport(timeout)
    with pytest.raises(WebProviderError) as timed_out:
        _search(_client())
    assert str(timed_out.value) == "The web provider failed: request timed out"
    assert len(requests) == 1

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    requests = exa_transport(broken)
    with pytest.raises(WebProviderError) as failed:
        _fetch(_client())
    assert str(failed.value) == "The web provider failed: network error"
    assert len(requests) == 1
    assert BASE_URL not in caplog.text


@pytest.mark.parametrize(
    "body",
    [b"not json", b"[1, 2]", b'{"no_results": true}'],
)
def test_a_malformed_body_is_a_malformed_json_error(
    body: bytes,
    exa_transport: Callable[[Handler], list[httpx.Request]],
) -> None:
    exa_transport(
        lambda request: httpx.Response(
            200, content=body, headers={"content-type": "application/json"}
        )
    )

    with pytest.raises(WebProviderError, match="malformed JSON response"):
        _search(_client())


def test_an_unconfigured_key_never_falls_back_to_the_environment(
    exa_transport: Callable[[Handler], list[httpx.Request]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EXA_API_KEY", "exa-ambient-env-key")
    requests = exa_transport(lambda request: httpx.Response(200, json={"results": []}))
    client = ExaWebClient(api_key="")

    assert client.configured is False
    assert client.provider == "exa"
    with pytest.raises(WebProviderError, match="not configured"):
        _search(client)
    assert requests == []


_WARNING_SCRIPT = """
import asyncio
import httpx

real = httpx.AsyncClient


def handler(request):
    return httpx.Response(200, json={"results": [], "warnings": [
        {"code": "IGNORED_FIELD", "path": "/x", "message": "SERVER-TEXT"}]})


httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler), **kw)

from app.infrastructure.web.exa_client import ExaWebClient

client = ExaWebClient(api_key="k", base_url="https://exa.example.invalid")
asyncio.run(client.search("q", max_results=5, search_depth="basic",
                          include_domains=[], exclude_domains=[]))
print("done")
"""


def test_the_module_filter_keeps_exa_warnings_off_stderr() -> None:
    # pytest resets warning filters around collection and every test, so the
    # import-time filter is checked in a fresh interpreter, as in production.
    completed = subprocess.run(
        [sys.executable, "-W", "default", "-c", _WARNING_SCRIPT],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "done"
    assert "SERVER-TEXT" not in completed.stderr
    assert "ExaWarning" not in completed.stderr


def test_api_warnings_never_reach_stderr_and_only_codes_are_logged(
    exa_transport: Callable[[Handler], list[httpx.Request]],
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    private = "https://intranet.example.invalid/private-page"
    exa_transport(
        lambda request: httpx.Response(
            200,
            json={
                "results": [],
                "warnings": [
                    {
                        "code": "IGNORED_FIELD",
                        "path": "/startCrawlDate",
                        "message": f"ignored for query about {private}",
                    }
                ],
            },
        )
    )
    caplog.set_level(logging.DEBUG, logger="app.infrastructure.web.exa_client")

    # pytest turns every warning into an error; apply the module's filter in
    # front of that, the order it has in production.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        warnings.filterwarnings("ignore", category=ExaWarning)
        response = _search(_client())

    assert response.results == []
    assert caught == []
    assert capsys.readouterr().err == ""
    assert "warnings=1 warning_codes=IGNORED_FIELD" in caplog.text
    assert private not in caplog.text


def test_success_logs_carry_only_the_url_digest(
    exa_transport: Callable[[Handler], list[httpx.Request]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    exa_transport(
        lambda request: httpx.Response(
            200, json={"requestId": "req-9", "results": [{"id": PAGE, "url": PAGE, "text": "Body"}]}
        )
    )
    caplog.set_level(logging.DEBUG, logger="app.infrastructure.web.exa_client")

    _fetch(_client())

    assert "url_hash=" in caplog.text
    assert "status=2xx" in caplog.text
    assert "request_id=req-9" in caplog.text
    for secret in (KEY, BASE_URL, PAGE, "example.com/original", "Body"):
        assert secret not in caplog.text


def test_an_error_body_is_never_logged_or_chained_unredacted(
    exa_transport: Callable[[Handler], list[httpx.Request]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    tail = "TAIL-BEYOND-THE-SNIPPET"
    exa_transport(lambda request: httpx.Response(500, text=f"boom {KEY} " + "x" * 400 + tail))
    caplog.set_level(logging.DEBUG, logger="app.infrastructure.web.exa_client")

    with pytest.raises(WebProviderError) as caught:
        _search(_client())

    assert KEY not in caplog.text
    assert tail not in caplog.text
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True


def test_a_malformed_body_is_not_kept_on_the_exception_chain(
    exa_transport: Callable[[Handler], list[httpx.Request]],
) -> None:
    exa_transport(
        lambda request: httpx.Response(
            200, content=f"<html>{KEY}</html>".encode(), headers={"content-type": "text/html"}
        )
    )

    with pytest.raises(WebProviderError) as caught:
        _search(_client())

    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True


def test_web_search_tool_requires_objective_in_the_new_schema() -> None:
    search = next(
        definition
        for definition in tool_definitions()
        if definition["function"]["name"] == "web_search"
    )
    parameters = search["function"]["parameters"]

    assert parameters["required"] == ["query", "objective"]
    assert parameters["properties"]["objective"]["description"] == (
        "Goal for this search turn; say which documents should rank first, "
        "which should be excluded, and what specific facts or figures to pull "
        "from them."
    )
