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

from openai import AsyncOpenAI, DefaultAsyncHttpx2Client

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
    """Build one SDK client for a single provider call."""
    return AsyncOpenAI(
        # An explicit key always: ``None`` would make the SDK read
        # ``OPENAI_API_KEY`` from the process environment.
        api_key=api_key or KEYLESS_API_KEY,
        base_url=base_url,
        timeout=timeout_seconds,
        max_retries=0,
        http_client=DefaultAsyncHttpx2Client(follow_redirects=False),
    )


__all__ = ["KEYLESS_API_KEY", "async_openai"]
