"""The one request every chat endpoint save test sends.

The prompt asks for an immediate one-word answer so a model replies rather
than deliberates, and the budget leaves room for a reasoning model to think
first. A test that ends in thinking without an answer still passes: the
endpoint accepted the key and the model and answered.
"""

PROBE_SYSTEM_PROMPT = (
    "You are a connection test. Answer at once with the requested word; "
    "do not think it over or explain."
)
PROBE_USER_PROMPT = "Reply with exactly the word OK and nothing else."
# Room for a reasoning model whose thinking cannot be turned off.
PROBE_MAX_TOKENS = 1024
