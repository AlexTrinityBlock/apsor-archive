"""The one place that constructs the official ``openai`` SDK client.

Every OpenAI-compatible call (DeepSeek and other chat endpoints, document
vision, and ``/embeddings``) goes through ``openai.AsyncOpenAI`` as the SDK
README shows (https://github.com/openai/openai-python): ``api_key``,
``base_url``, ``timeout``, ``max_retries``, and ``http_client``. DeepSeek's own
API documentation uses the same SDK with its ``base_url``
(https://api-docs.deepseek.com/).

* ``max_retries=0``: the SDK retries connection errors, 408, 409, 429, and 5xx
  twice by default (README "Retries"). The archive owns retry policy itself: an
  account slot switches to its explicit backup endpoint immediately on a
  provider failure, and the agent's short whole-chain retry starts again at the
  primary (``fallbacks.py``). A hidden SDK retry would delay that switch and
  bill the primary repeatedly.
* ``timeout``: the endpoint's per-read timeout, as the SDK's default of ten
  minutes would outlive every deadline the callers enforce.
* ``http_client=DefaultAsyncHttpx2Client(follow_redirects=False)``: the SDK's
  recommended HTTP client with redirects off (README "Mutual TLS" shows the same
  setting). A provider endpoint is a fixed, root-configured URL; following a
  redirect would resend the prompt to wherever the server pointed.

One SDK client is created per call and closed with ``async with`` (README
"Managing HTTP resources"), so no connection pool outlives the event loop that
opened it.
"""

import logging
import os

from openai import AsyncOpenAI, DefaultAsyncHttpx2Client, Omit

logger = logging.getLogger(__name__)

# Process environment the SDK reads when a client is built (``AsyncOpenAI``
# docstring: ``api_key`` from ``OPENAI_API_KEY``, ``organization`` from
# ``OPENAI_ORG_ID``, ``project`` from ``OPENAI_PROJECT_ID``; the client also
# reads ``OPENAI_ADMIN_KEY``, ``OPENAI_BASE_URL``, and ``OPENAI_CUSTOM_HEADERS``,
# whose lines become default headers on every request). The archive never
# configures a provider through these names: an endpoint row supplies the key
# and URL, and the settings read only ``APSOR_*`` names. Left in place, they
# would override the row's key or add headers to every endpoint, so they are
# removed from this process once, when the SDK adapter is first imported.
SDK_ENVIRONMENT = (
    "OPENAI_API_KEY",
    "OPENAI_ADMIN_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_ORG_ID",
    "OPENAI_PROJECT_ID",
    "OPENAI_CUSTOM_HEADERS",
)


def clear_sdk_environment() -> list[str]:
    """Remove the SDK's ambient variables; return the names that were set."""
    removed = [name for name in SDK_ENVIRONMENT if os.environ.pop(name, None) is not None]
    if removed:
        # Names only: a value may be a key.
        logger.warning(
            "ignoring openai SDK environment variables; endpoint rows configure "
            "every provider names=%s",
            ",".join(removed),
        )
    return removed


clear_sdk_environment()

# The SDK refuses to start without a credential (``OpenAIError: Missing
# credentials``), but the default local embedding service takes none. vLLM's
# OpenAI-compatible server documentation passes ``api_key="EMPTY"`` to the SDK
# for exactly this case (https://docs.vllm.ai/en/latest/serving/openai_compatible_server.html).
# It is not a secret and is sent only to the configured keyless endpoint.
KEYLESS_API_KEY = "EMPTY"


def async_openai(
    *,
    api_key: str | None,
    base_url: str,
    timeout_seconds: float,
) -> AsyncOpenAI:
    """Build one SDK client for a single provider call.

    The key is given explicitly, and also as the ``Authorization`` default
    header: an explicit header wins over any ambient ``OPENAI_CUSTOM_HEADERS``
    authorization. ``organization``/``project`` cannot be switched off with
    ``None`` (the SDK then reads the environment), so their headers are
    removed with ``openai.Omit()``, the SDK's marker for an omitted header.
    """
    key = api_key or KEYLESS_API_KEY
    return AsyncOpenAI(
        api_key=key,
        base_url=base_url,
        timeout=timeout_seconds,
        max_retries=0,
        default_headers={
            "Authorization": f"Bearer {key}",
            "OpenAI-Organization": Omit(),  # type: ignore[dict-item]
            "OpenAI-Project": Omit(),  # type: ignore[dict-item]
        },
        http_client=DefaultAsyncHttpx2Client(follow_redirects=False),
    )


__all__ = ["KEYLESS_API_KEY", "SDK_ENVIRONMENT", "async_openai", "clear_sdk_environment"]
