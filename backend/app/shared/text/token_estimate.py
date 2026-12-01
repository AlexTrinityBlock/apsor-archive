"""A cheap, deterministic, offline estimate of LLM tokens.

File chunking is sized in tokens, but the archive talks to several providers
whose tokenizers differ, and a tokenizer library would download vocabulary
files at runtime. Chunk boundaries only need to be roughly right, so this
module counts "estimated tokens" with fixed rules that need no data:

* one CJK ideograph, kana, or hangul syllable is one token;
* a run of Latin letters or digits is one token per started group of four
  characters (``ceil(len / 4)``);
* any other non-whitespace character (punctuation, symbols, other scripts) is
  one token;
* whitespace is free.

The rules are additive across whitespace, which lets the chunker keep a
running total. Changing them changes chunk boundaries, so bump
``ESTIMATOR_VERSION``: it is part of every token-based chunk profile key and
marks existing indexes as out of date.
"""

import re
from typing import Final

ESTIMATOR_VERSION: Final[str] = "e1"

_TOKEN_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"[぀-ヿ㐀-䶿一-鿿豈-﫿가-힯]"
    r"|[0-9A-Za-zÀ-ɏ]{1,4}"
    r"|\S"
)


def estimate_tokens(text: str) -> int:
    """Return the estimated token count of ``text``."""
    return sum(1 for _match in _TOKEN_PATTERN.finditer(text))


def token_spans(text: str) -> list[tuple[int, int]]:
    """Return the ``(start, end)`` character span of every estimated token."""
    return [match.span() for match in _TOKEN_PATTERN.finditer(text)]


__all__ = ["ESTIMATOR_VERSION", "estimate_tokens", "token_spans"]
