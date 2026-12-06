"""``.env`` previews never show a value, including multi-line ones (python-dotenv)."""

from app.module.knowledge.domain.thumbnail_domain import (
    ENV_MASK,
    MIN_READY_ENV_VERSION,
    MIN_READY_SNAPSHOT_VERSION,
    mask_env_text,
    min_ready_version_for,
    plain_snapshot_lines,
)
from app.module.knowledge.service.card_preview import text_card_preview

PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"
PEM_TAIL = "AQAB=="

ENV = f"""# Service keys
export API_KEY="sk-live-secret"
PRIVATE_KEY="-----BEGIN PRIVATE KEY-----
{PEM_BODY}
# not a comment, still the key
{PEM_TAIL}
-----END PRIVATE KEY-----"
SINGLE='single quoted secret'
ESCAPED="line1\\nline2"
EMPTY=

AFTER=plain-secret # trailing comment
"""

SECRETS = (
    "sk-live-secret",
    PEM_BODY,
    PEM_TAIL,
    "BEGIN PRIVATE",
    "not a comment",
    "single quoted secret",
    "line1",
    "plain-secret",
)


def _assert_no_secret(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text, secret


def test_multiline_pem_export_comments_and_quotes_are_masked() -> None:
    masked = mask_env_text(ENV)
    _assert_no_secret(masked)
    assert masked.splitlines() == [
        "# Service keys",
        "export API_KEY=" + ENV_MASK,
        "PRIVATE_KEY=" + ENV_MASK,
        ENV_MASK,
        ENV_MASK,
        ENV_MASK,
        ENV_MASK,
        "SINGLE=" + ENV_MASK,
        "ESCAPED=" + ENV_MASK,
        "EMPTY=",
        "",
        "AFTER=" + ENV_MASK,
    ]


def test_a_value_cut_by_the_preview_head_is_masked_with_everything_after_it() -> None:
    head = f'A=1\nPEM="-----BEGIN PRIVATE KEY-----\n{PEM_BODY}\n{PEM_TAIL}\n# later\nB=2'
    masked = mask_env_text(head)
    _assert_no_secret(masked)
    assert masked.splitlines() == ["A=" + ENV_MASK] + [ENV_MASK] * 5


def test_unparsable_and_bare_lines_are_masked() -> None:
    masked = mask_env_text("A=1\njust-a-token-on-its-own\nB=2")
    assert masked.splitlines() == ["A=" + ENV_MASK, ENV_MASK, ENV_MASK]


def test_snapshot_and_card_preview_use_the_same_masking() -> None:
    lines = [line.text for line in plain_snapshot_lines(ENV, mask_values=True)]
    _assert_no_secret("\n".join(lines))
    assert lines[2] == "PRIVATE_KEY=" + ENV_MASK
    card = text_card_preview(ENV.encode(), ".env")
    assert card is not None
    _assert_no_secret(card.text)


def test_old_env_thumbnails_are_redrawn() -> None:
    assert min_ready_version_for(".ENV") == MIN_READY_ENV_VERSION
    assert MIN_READY_ENV_VERSION > MIN_READY_SNAPSHOT_VERSION
    assert min_ready_version_for(".txt") == MIN_READY_SNAPSHOT_VERSION
