"""Honest, redacted descriptions of a failed provider call.

A failed or retried model call is described three ways: a stable category code
whose plain-language copy the client owns (the ``CATEGORY_*`` values of the
knowledge slice's ``provider_error_category``: balance, key, permission,
model, request shape, rate limit, overload, server error, timeout, network,
context too long, output limit), a details record with the
provider's own error (HTTP status, error code and type, message, request id,
endpoint, model, attempt, finish reason) that is stored on the failure entry
and shown in a collapsible block, and a short ``<provider_error>`` notice the
agent reads on its next request. Every provider-supplied string is redacted:
keys, bearer tokens, auth headers, and credentials in URLs never leave here.
Everything is pure.
"""

import re
from collections.abc import Mapping
from typing import Any

from app.module.agent.domain.xml_domain import attributes, xml_text
from app.module.knowledge.exception.domain_error import (
    CATEGORY_CONTEXT_TOO_LONG,
    CATEGORY_OUTPUT_LIMIT,
    CATEGORY_PROVIDER_ERROR,
    CATEGORY_TIMEOUT,
    TRANSIENT_CATEGORIES,
)

CODE_OUTPUT_LIMIT = CATEGORY_OUTPUT_LIMIT
CODE_CONTEXT_TOO_LONG = CATEGORY_CONTEXT_TOO_LONG
CODE_PROVIDER_TIMEOUT = CATEGORY_TIMEOUT
CODE_PROVIDER_ERROR = CATEGORY_PROVIDER_ERROR

# An automatic retry waits one second. A provider's own Retry-After is
# honoured up to this many seconds; a longer one means a retry now cannot help,
# so the step stops with the honest rate-limit warning instead.
RETRY_DELAY_SECONDS = 1.0
MAX_HONOURED_RETRY_AFTER_SECONDS = 5.0
_MESSAGE_LIMIT = 300
_REDACTED = "[redacted]"

# Credentials embedded in a URL: scheme://user:secret@host
_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@")
# Ordered: the most specific secret shapes first.
_SECRET_PATTERNS = (
    # Authorization-style headers and bearer/basic tokens.
    re.compile(
        r"(?i)\b(authorization|x-api-key|api-key|proxy-authorization)\s*[:=]\s*\S+(\s+\S+)?"
    ),
    re.compile(r"(?i)\b(bearer|basic)\s+[a-z0-9._~+/=-]{8,}"),
    # "token <value>" only when the value looks like a key: at least 20
    # characters with both letters and digits ("token limit exceeded" stays).
    re.compile(
        r"(?i)\b(?:(?:api|access|auth|bearer)[ _-]?)?token\s+"
        r"(?=[a-z0-9._~+/=-]*\d)(?=[a-z0-9._~+/=-]*[a-z])[a-z0-9._~+/=-]{20,}"
    ),
    # JSON members whose name says secret: "api_key": "...", "X-Api-Key": "...".
    re.compile(
        r"(?i)\"(api[_-]?key|x-api-key|access[_-]?token|secret|password|token|"
        r"authorization)\"\s*:\s*\"[^\"]*\""
    ),
    # key=value pairs whose name says secret.
    re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|secret|password|token|key)\s*[=:]\s*[^\s&,;\"']+"
    ),
    # Well-known key prefixes (OpenAI/DeepSeek/Anthropic style, GitHub, AWS).
    re.compile(r"\b(sk|pk|rk)-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
)


def redact(value: object, limit: int | None = _MESSAGE_LIMIT) -> str | None:
    """Return a provider string with secrets replaced, collapsed and clipped.

    ``limit=None`` keeps the whole (redacted) text, for logs.
    """
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text:
        return None
    text = _URL_CREDENTIALS.sub(lambda match: f"{match.group(1)}{_REDACTED}@", text)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(_REDACTED, text)
    return text if limit is None else text[:limit]


def failure_code(error: BaseException | None) -> str:
    """Return the category code whose copy matches what really happened.

    A provider error classifies itself (HTTP status plus the provider's own
    type, code, and message). An agent-side output limit and a bare timeout
    are mapped here; anything else is the generic ``provider_error``.
    """
    category = getattr(error, "category", None)
    if isinstance(category, str) and category:
        return category
    if error is not None and type(error).__name__ == "AgentOutputLimitError":
        return CODE_OUTPUT_LIMIT
    if isinstance(error, TimeoutError):
        return CODE_PROVIDER_TIMEOUT
    return CODE_PROVIDER_ERROR


def is_transient(error: BaseException | None) -> bool:
    """Whether an automatic retry of the same request can succeed.

    Balance, key, permission, model, and request-shape failures are never
    retried: only a person can fix them. A transient failure is retried
    unless the provider asked for a longer wait than the archive honours.
    """
    code = failure_code(error)
    if code == CODE_PROVIDER_ERROR:
        transient = bool(getattr(error, "retryable", False))
    else:
        transient = code in TRANSIENT_CATEGORIES
    if not transient:
        return False
    hint = getattr(error, "retry_after_seconds", None)
    return not (isinstance(hint, (int, float)) and hint > MAX_HONOURED_RETRY_AFTER_SECONDS)


def retry_delay(error: BaseException | None) -> float:
    """Return the wait before the next attempt: one second, or Retry-After."""
    hint = getattr(error, "retry_after_seconds", None)
    if isinstance(hint, (int, float)) and hint > RETRY_DELAY_SECONDS:
        return float(min(hint, MAX_HONOURED_RETRY_AFTER_SECONDS))
    return RETRY_DELAY_SECONDS


def provider_error_details(
    error: BaseException | None,
    *,
    endpoint: str,
    model: str,
    attempt: int,
    max_attempts: int,
    finish_reason: str | None = None,
    tool: str | None = None,
    argument_chars: int | None = None,
) -> dict[str, Any]:
    """Return the redacted record of one failed call; ``None`` fields dropped.

    ``tool`` and ``argument_chars`` name a tool call cut off at the output
    limit and how many argument characters arrived before the cut. When a
    backup chain raised the error, it names the endpoint that really failed
    (``failed_endpoint`` / ``failed_model``), and the endpoints that failed
    before it become ``attempts``, earliest first.
    """
    endpoint = getattr(error, "failed_endpoint", None) or endpoint
    model = getattr(error, "failed_model", None) or model
    earlier = getattr(error, "earlier_failures", None) or []
    message = getattr(error, "provider_error_message", None) or (
        str(error) if error is not None else None
    )
    max_tokens = getattr(error, "max_tokens", None)
    reasoning_chars = getattr(error, "reasoning_chars", None)
    values: dict[str, Any] = {
        "category": failure_code(error),
        "status_code": getattr(error, "status_code", None),
        "error_code": redact(getattr(error, "provider_error_code", None), 80),
        "error_type": redact(
            getattr(error, "provider_error_type", None)
            or (type(error).__name__ if error is not None else None),
            80,
        ),
        "message": redact(message),
        "request_id": redact(getattr(error, "provider_request_id", None), 120),
        "endpoint": redact(endpoint, 120),
        "model": redact(model, 120),
        "attempt": attempt,
        "max_attempts": max_attempts,
        "finish_reason": redact(finish_reason, 40),
        "max_tokens": max_tokens if isinstance(max_tokens, int) else None,
        "retry_after_s": (
            retry_after
            if isinstance(retry_after := getattr(error, "retry_after_seconds", None), (int, float))
            else None
        ),
        "reasoning_chars": reasoning_chars if isinstance(reasoning_chars, int) else None,
        "tool": redact(tool, 80),
        "argument_chars": argument_chars,
        "attempts": [
            _attempt_record(label, attempt_model, attempt_error)
            for label, attempt_model, attempt_error in earlier
        ]
        or None,
    }
    return {key: value for key, value in values.items() if value not in (None, "")}


def _attempt_record(label: str, model: str | None, error: BaseException) -> dict[str, Any]:
    """One earlier endpoint's failure, as the details block lists it."""
    message = getattr(error, "provider_error_message", None) or str(error)
    values: dict[str, Any] = {
        "endpoint": redact(label, 120),
        "model": redact(model, 120),
        "category": failure_code(error),
        "status_code": getattr(error, "status_code", None),
        "error_code": redact(getattr(error, "provider_error_code", None), 80),
        "error_type": redact(getattr(error, "provider_error_type", None), 80),
        "message": redact(message),
        "request_id": redact(getattr(error, "provider_request_id", None), 120),
    }
    return {key: value for key, value in values.items() if value not in (None, "")}


# What the run did about a failure, in the permanent record's words.
_ACTIONS = {
    "compaction": "The conversation was compacted and the step was tried again.",
    "retry": "The cut-off tool call was not run; the step was tried again.",
    "stopped": "The run stopped here; the person sees this error.",
}


def render_failure_record(details: Mapping[str, Any], *, action: str) -> str:
    """Return the permanent ``<provider_failure>`` record the agent keeps seeing.

    It is stored once, append-only, after a failure the run recovered from or
    stopped at, so later requests still show what failed and what was done.
    """
    shown = {
        key: details[key]
        for key in ("category", "endpoint", "model", "status_code", "error_code", "tool")
        if key in details
    }
    shown["action"] = action
    message = str(details.get("message") or "none")
    body = (
        f"A model call failed ({details.get('category', CODE_PROVIDER_ERROR)}). "
        f"Provider message: {message}. {_ACTIONS.get(action, _ACTIONS['stopped'])}"
    )
    opening = f"<provider_failure{attributes(shown, sort_keys=True)}>"
    return f"{opening}{xml_text(body)}</provider_failure>"


def render_provider_error_notice(details: Mapping[str, Any], *, retried: bool) -> str:
    """Return the ``<provider_error>`` notice the agent reads on its next request.

    It says what failed, in the provider's own words, and that any partial
    output of the failed attempt was discarded, so the agent can continue the
    step and tell the person what happened if it matters.
    """
    shown = {
        key: details[key]
        for key in (
            "category",
            "status_code",
            "error_code",
            "error_type",
            "request_id",
            "model",
            "attempt",
            "max_attempts",
            "finish_reason",
            "max_tokens",
            "tool",
            "argument_chars",
        )
        if key in details
    }
    action = (
        "The partial output of that attempt was discarded and the step is being "
        "retried; continue the step normally. If it matters, tell the person "
        "briefly what happened."
        if retried
        else "Continue from here; if it matters, tell the person briefly what happened."
    )
    message = str(details.get("message") or "")
    body = (
        f"The previous model call failed ({details.get('category', CODE_PROVIDER_ERROR)}). "
        f"Provider message: {message or 'none'}. {action}"
    )
    return f"<provider_error{attributes(shown, sort_keys=True)}>{xml_text(body)}</provider_error>"


__all__ = [
    "CODE_CONTEXT_TOO_LONG",
    "CODE_OUTPUT_LIMIT",
    "CODE_PROVIDER_ERROR",
    "CODE_PROVIDER_TIMEOUT",
    "MAX_HONOURED_RETRY_AFTER_SECONDS",
    "RETRY_DELAY_SECONDS",
    "failure_code",
    "is_transient",
    "provider_error_details",
    "redact",
    "render_failure_record",
    "render_provider_error_notice",
    "retry_delay",
]
