"""``.env`` previews never show a value, including multi-line ones (python-dotenv)."""

import io
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from dotenv import dotenv_values

from app.module.knowledge.domain.thumbnail_domain import (
    ENV_MASK,
    MIN_READY_SNAPSHOT_VERSION,
    MIN_READY_TEXT_HEAD_VERSION,
    SNAPSHOT_TEXT_HEAD_BYTES,
    mask_env_text,
    min_ready_version_for,
    plain_snapshot_lines,
)
from app.module.knowledge.service.card_preview import text_card_preview

# Built from pieces so a secret scanner does not mistake the fixture for a key.
PEM_KIND = "PRIVATE" + " KEY"
PEM_BEGIN = "-----" + "BEGIN " + PEM_KIND + "-----"
PEM_END = "-----" + "END " + PEM_KIND + "-----"
PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"
PEM_TAIL = "AQAB=="

ENV = f"""# Service keys
# OLD_API_KEY=sk-old-secret
#export LEGACY = 'legacy-secret'
#EMPTY_OLD=
export API_KEY="sk-live-secret"
PRIVATE_KEY="{PEM_BEGIN}
{PEM_BODY}
# not a comment, still the key
{PEM_TAIL}
{PEM_END}"
SINGLE='single quoted secret'
ESCAPED="line1\\nline2"
EMPTY=

AFTER=plain-secret # trailing comment
"""

SECRETS = (
    "sk-old-secret",
    "legacy-secret",
    "sk-live-secret",
    PEM_BODY,
    PEM_TAIL,
    "BEGIN " + PEM_KIND,
    "not a comment",
    "single quoted secret",
    "line1",
    "plain-secret",
    "MIIEsecretbody",
    "moresecret",
)


def _assert_no_secret(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text, secret


def test_multiline_pem_export_comments_and_quotes_are_masked() -> None:
    masked = mask_env_text(ENV)
    _assert_no_secret(masked)
    assert masked.splitlines() == [
        "# Service keys",
        "# OLD_API_KEY=" + ENV_MASK,
        "#export LEGACY =" + ENV_MASK,
        "#EMPTY_OLD=",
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


def test_a_commented_out_multiline_value_is_masked_to_its_closing_quote() -> None:
    text = (
        "# old key, rotated\n"
        f'# OLD="{PEM_BEGIN}\n'
        "# MIIEsecretbody\n"
        "# moresecret==\n"
        f'# {PEM_END}"\n'
        "# kept note\n"
        "A=1"
    )
    masked = mask_env_text(text)
    _assert_no_secret(masked)
    assert masked.splitlines() == [
        "# old key, rotated",
        "# OLD=" + ENV_MASK,
        "# " + ENV_MASK,
        "# " + ENV_MASK,
        "# " + ENV_MASK,
        "# kept note",
        "A=" + ENV_MASK,
    ]


def test_doubled_and_spaced_comment_markers_are_masked_too() -> None:
    # An editor's toggle-comment on a commented line gives ``##`` or ``# #``.
    text = "## K1=secret1\n# # K2=secret2\n  #  #  # K3=secret3\n## plain note"
    masked = mask_env_text(text)
    for secret in ("secret1", "secret2", "secret3"):
        assert secret not in masked
    assert masked.splitlines() == [
        "## K1=" + ENV_MASK,
        "# # K2=" + ENV_MASK,
        "  #  #  # K3=" + ENV_MASK,
        "## plain note",
    ]


def test_a_doubly_commented_multiline_pem_is_masked() -> None:
    text = f'## OLD="{PEM_BEGIN}\n## MIIEsecretbody\n# # moresecret==\n## {PEM_END}"\n## note'
    masked = mask_env_text(text)
    _assert_no_secret(masked)
    assert masked.splitlines() == [
        "## OLD=" + ENV_MASK,
        "## " + ENV_MASK,
        "# # " + ENV_MASK,
        "## " + ENV_MASK,
        "## note",
    ]


def test_a_commented_out_value_never_closed_masks_the_rest_of_its_run() -> None:
    text = f'# OLD="{PEM_BEGIN}\n# MIIEsecretbody\n# moresecret==\n\n# after the run'
    masked = mask_env_text(text)
    _assert_no_secret(masked)
    assert masked.splitlines() == [
        "# " + ENV_MASK,
        "# " + ENV_MASK,
        "# " + ENV_MASK,
        "",
        "# after the run",
    ]


def test_a_value_cut_by_the_preview_head_is_masked_with_everything_after_it() -> None:
    head = f'A=1\nPEM="{PEM_BEGIN}\n{PEM_BODY}\n{PEM_TAIL}\n# later\nB=2'
    masked = mask_env_text(head)
    _assert_no_secret(masked)
    assert masked.splitlines() == ["A=" + ENV_MASK] + [ENV_MASK] * 5


def test_card_preview_of_an_env_file_cut_mid_pem_shows_no_secret() -> None:
    body = "\n".join([PEM_BODY] * (SNAPSHOT_TEXT_HEAD_BYTES // len(PEM_BODY) + 10))
    data = f'A=1\nPEM="{PEM_BEGIN}\n{body}\n{PEM_END}"\nB=2\n'.encode()
    assert len(data) > SNAPSHOT_TEXT_HEAD_BYTES + 1
    card = text_card_preview(data[: SNAPSHOT_TEXT_HEAD_BYTES + 1], ".env", more=True)
    assert card is not None
    _assert_no_secret(card.text)
    assert card.text.splitlines()[0] == "A=" + ENV_MASK


def test_unparsable_and_bare_lines_are_masked() -> None:
    masked = mask_env_text("A=1\njust-a-token-on-its-own\nB=2")
    assert masked.splitlines() == ["A=" + ENV_MASK, ENV_MASK, ENV_MASK]


def test_snapshot_and_card_preview_use_the_same_masking() -> None:
    lines = [line.text for line in plain_snapshot_lines(ENV, mask_values=True)]
    _assert_no_secret("\n".join(lines))
    assert lines[5] == "PRIVATE_KEY=" + ENV_MASK
    card = text_card_preview(ENV.encode(), ".env")
    assert card is not None
    _assert_no_secret(card.text)


def test_old_env_thumbnails_are_redrawn() -> None:
    assert min_ready_version_for(".ENV") == MIN_READY_TEXT_HEAD_VERSION
    assert MIN_READY_TEXT_HEAD_VERSION > MIN_READY_SNAPSHOT_VERSION
    assert min_ready_version_for(".docx") == MIN_READY_SNAPSHOT_VERSION


def test_comment_lines_that_are_not_assignments_stay() -> None:
    text = "# Keys for the dev box\n# see the wiki, section 3\nA=1"
    assert mask_env_text(text).splitlines() == [
        "# Keys for the dev box",
        "# see the wiki, section 3",
        "A=" + ENV_MASK,
    ]


BROKEN = "A=1\nB='unterminated\nC=3"


def _dotenv_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == "dotenv.main"]


def test_preview_parse_warnings_are_dropped_only_while_masking(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="dotenv.main"):
        mask_env_text(BROKEN)
        assert not _dotenv_records(caplog)
        dotenv_values(stream=io.StringIO(BROKEN))
        assert _dotenv_records(caplog)


def test_preview_parse_warnings_are_dropped_on_an_executor_thread(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Snapshots render on executor threads; the filter's flag is a ContextVar,
    # so it is set and cleared on that thread and never leaks to another one.
    with caplog.at_level(logging.WARNING, logger="dotenv.main"):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(mask_env_text, BROKEN).result()
            assert not _dotenv_records(caplog)
            pool.submit(dotenv_values, stream=io.StringIO(BROKEN)).result()
        assert _dotenv_records(caplog)
