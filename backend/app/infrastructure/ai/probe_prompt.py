"""The one request every chat endpoint test sends.

The default is a natural exchange, the kind of message a person would send,
and root may replace the user message for one save test (``test_prompt``,
never stored). The budget leaves room for a reasoning model to think first.
A test that ends in thinking without an answer still passes: the endpoint
accepted the key and the model and answered.
"""

PROBE_SYSTEM_PROMPT = "You are a helpful assistant."
PROBE_USER_PROMPT = "Hi! Please reply with a short greeting."
# Room for a reasoning model whose thinking cannot be turned off.
PROBE_MAX_TOKENS = 1024


def probe_user_prompt(prompt: str | None) -> str:
    """Return the given test message, or the default when none is given."""
    if prompt is None:
        return PROBE_USER_PROMPT
    return prompt.strip() or PROBE_USER_PROMPT


__all__ = ["PROBE_MAX_TOKENS", "PROBE_SYSTEM_PROMPT", "PROBE_USER_PROMPT", "probe_user_prompt"]
