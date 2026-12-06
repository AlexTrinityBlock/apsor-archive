"""Model-facing XML escaping: byte-identical for legal text, well-formed for any text."""

from xml.etree.ElementTree import fromstring as parse

import pytest

from app.module.agent.domain.xml_domain import (
    XML_REPLACEMENT_CHAR,
    attributes,
    xml_attr,
    xml_chars,
    xml_text,
)


def _previous_text(value: object) -> str:
    """The hand-written escape this module used before ``saxutils``."""
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _previous_attr(value: object) -> str:
    if isinstance(value, bool):
        return '"true"' if value else '"false"'
    escaped = _previous_text(value).replace('"', "&quot;").replace("'", "&apos;")
    return f'"{escaped}"'


LEGAL = [
    "",
    "plain words",
    "&<>\"'",
    "a & b < c > d \"quoted\" 'single'",
    "&amp; already escaped &lt;tag&gt;",
    '<tool_result name="x">]]></tool_result>',
    "tab\there\nnew line\r\ncarriage",
    "公園 散歩 café naïve — “curly” ‘quotes’ …",
    "emoji 🌳🍎 and astral 𝄞",
    "\ud7ff\ue000\ufffd\U00010000\U0010ffff",
    "/path/to/file (1).md",
    "C:\\temp\\harvest",
    "x" * 500,
    12345,
    3.5,
    None,
]


@pytest.mark.parametrize("value", LEGAL)
def test_legal_values_render_byte_identical_to_the_previous_escape(value: object) -> None:
    assert xml_text(value) == _previous_text(value)
    assert xml_attr(value) == _previous_attr(value)


def test_booleans_and_attribute_strings_are_unchanged() -> None:
    assert xml_attr(True) == '"true"' and xml_attr(False) == '"false"'
    assert attributes({"name": "a&b", "n": 3, "ok": True}) == (' name="a&amp;b" n="3" ok="true"')


ILLEGAL = [
    "\x00",
    "\x01",
    "\x08",
    "\x0b",
    "\x0c",
    "\x0e",
    "\x1f",
    "\ufffe",
    "\uffff",
    "\ud800",
    "\udfff",
]


@pytest.mark.parametrize("char", ILLEGAL, ids=[f"U+{ord(c):04X}" for c in ILLEGAL])
def test_characters_outside_the_xml_char_production_are_replaced(char: str) -> None:
    value = f"a{char}b&c"
    assert xml_chars(value) == f"a{XML_REPLACEMENT_CHAR}b&c"
    assert xml_text(value) == f"a{XML_REPLACEMENT_CHAR}b&amp;c"
    assert xml_attr(value) == f'"a{XML_REPLACEMENT_CHAR}b&amp;c"'


def test_output_with_any_character_parses_as_xml() -> None:
    every_bmp = "".join(chr(code) for code in range(0x10000))
    element = parse(f"<r a={xml_attr(every_bmp)}>{xml_text(every_bmp)}</r>")
    assert element.text is not None and element.get("a") is not None
    assert len(element.text) == len(every_bmp)
