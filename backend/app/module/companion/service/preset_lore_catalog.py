"""Load the shipped preset stories from ``app/module/companion/lore``.

English is canonical: each preset is ``lore/<id>.json`` (``schema`` 1) and owns
the fragment ids, weights, and themes. Optional translations live in
``lore/zh-TW/<id>.json`` and ``lore/zh-CN/<id>.json`` with the same ids; a
translation may override ``name``, ``persona``, and each fragment's ``text``.
Anything missing falls back to English per item, so told progress stays
locale-independent. ``canon.json`` names the shared world entities that a
fragment's ``refs`` may point at. Themes are editor metadata only: recall is
semantic and never gated by keywords.

``shared/*.json`` (``kind`` ``shared``) is the world knowledge every built-in
librarian carries: fragments with the same schema plus ``era`` and ``years``
(Archive years counted from the first lamp in the Reading Hall). They are
appended to every preset's fragments as ``kind="world"`` items, translated from
``<locale>/shared/<file>`` the same way, so each librarian's copy-on-write
editing and progress work unchanged.

The files are read once per process and validated strictly; a malformed shipped
file is a deployment bug, so it raises.
"""

import json
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from app.module.companion.domain.story_domain import (
    ERA_MAX_CHARS,
    FRAGMENT_MAX_CHARS,
    LEGACY_TIER_WEIGHTS,
    LORE_WEIGHTS,
    PERSONA_MAX_CHARS,
    STORY_LOCALES,
    YEARS_MAX_CHARS,
    LoreFragment,
    LoreKind,
    LoreWeight,
    PresetStory,
    is_fragment_key,
    normalize_themes,
)

LORE_DIRECTORY = Path(__file__).resolve().parent.parent / "lore"
SHARED_DIRECTORY_NAME = "shared"
_RESERVED_FILES = frozenset({"canon.json"})


class PresetLoreError(RuntimeError):
    """A shipped lore file is malformed."""


def _canon_entities(directory: Path) -> frozenset[str] | None:
    path = directory / "canon.json"
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    entities = raw.get("entities") if isinstance(raw, dict) else None
    if not isinstance(entities, dict) or not all(isinstance(key, str) for key in entities):
        raise PresetLoreError("canon.json: expected an entities object")
    return frozenset(entities)


def _optional_label(raw: Any, name: str, limit: int, source: str, key: str) -> str | None:
    value = raw.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise PresetLoreError(f"{source}: fragment {key} {name} must be a short string")
    return value.strip() or None


def _fragment(raw: Any, source: str, kind: LoreKind = "personal") -> LoreFragment:
    if not isinstance(raw, dict):
        raise PresetLoreError(f"{source}: every fragment must be an object")
    key = raw.get("id")
    text = raw.get("text")
    # ``weight`` replaced ``tier``; older seed files still say tier.
    weight = raw.get("weight", LEGACY_TIER_WEIGHTS.get(str(raw.get("tier")), raw.get("tier")))
    themes = raw.get("themes", [])
    if not isinstance(key, str) or not is_fragment_key(key):
        raise PresetLoreError(f"{source}: invalid fragment id {key!r}")
    if not isinstance(text, str) or not text.strip() or len(text) > FRAGMENT_MAX_CHARS:
        raise PresetLoreError(f"{source}: fragment {key} text is empty or too long")
    if weight not in LORE_WEIGHTS:
        raise PresetLoreError(f"{source}: fragment {key} has invalid weight {weight!r}")
    if not isinstance(themes, list) or not all(isinstance(item, str) for item in themes):
        raise PresetLoreError(f"{source}: fragment {key} themes must be strings")
    refs = raw.get("refs", [])
    if not isinstance(refs, list) or not all(isinstance(item, str) for item in refs):
        raise PresetLoreError(f"{source}: fragment {key} refs must be strings")
    return LoreFragment(
        key=key,
        text=text.strip(),
        themes=normalize_themes(themes),
        weight=cast(LoreWeight, weight),
        refs=tuple(dict.fromkeys(item.strip() for item in refs if item.strip())),
        kind=kind,
        era=_optional_label(raw, "era", ERA_MAX_CHARS, source, key),
        years=_optional_label(raw, "years", YEARS_MAX_CHARS, source, key),
    )


def parse_preset(raw: Any, source: str) -> PresetStory:
    """Validate one decoded canonical (English) preset document."""
    if not isinstance(raw, dict) or raw.get("schema") != 1:
        raise PresetLoreError(f"{source}: expected an object with schema 1")
    preset_id = raw.get("id")
    name = raw.get("name")
    persona = raw.get("persona")
    fragments = raw.get("fragments")
    if not isinstance(preset_id, str) or not is_fragment_key(preset_id):
        raise PresetLoreError(f"{source}: invalid preset id")
    if not isinstance(name, str) or not name.strip():
        raise PresetLoreError(f"{source}: missing name")
    if not isinstance(persona, str) or not persona.strip() or len(persona) > PERSONA_MAX_CHARS:
        raise PresetLoreError(f"{source}: persona is empty or too long")
    if not isinstance(fragments, list):
        raise PresetLoreError(f"{source}: fragments must be a list")
    parsed = tuple(_fragment(item, source) for item in fragments)
    keys = [fragment.key for fragment in parsed]
    if len(keys) != len(set(keys)):
        raise PresetLoreError(f"{source}: duplicate fragment ids")
    return PresetStory(
        preset_id=preset_id,
        name=name.strip(),
        persona=persona.strip(),
        fragments=parsed,
    )


def translated_texts(raw: Any, source: str) -> dict[str, str]:
    """Return ``fragment id -> text`` of one translation file (valid texts only)."""
    if not isinstance(raw, dict):
        raise PresetLoreError(f"{source}: expected an object")
    texts: dict[str, str] = {}
    for item in raw.get("fragments") or []:
        if not isinstance(item, dict):
            raise PresetLoreError(f"{source}: every fragment must be an object")
        key = item.get("id")
        text = item.get("text")
        if not isinstance(key, str) or not isinstance(text, str):
            raise PresetLoreError(f"{source}: fragments need string id and text")
        if text.strip() and len(text) <= FRAGMENT_MAX_CHARS:
            texts[key] = text.strip()
    return texts


def apply_translation(base: PresetStory, raw: Any, source: str) -> PresetStory:
    """Overlay one translation on the English story, falling back per item."""
    if not isinstance(raw, dict):
        raise PresetLoreError(f"{source}: expected an object")
    if raw.get("id") not in (None, base.preset_id):
        raise PresetLoreError(f"{source}: id must match the English preset")
    name = raw.get("name")
    persona = raw.get("persona")
    texts = translated_texts(raw, source)
    return PresetStory(
        preset_id=base.preset_id,
        name=name.strip() if isinstance(name, str) and name.strip() else base.name,
        persona=(
            persona.strip()
            if isinstance(persona, str) and persona.strip() and len(persona) <= PERSONA_MAX_CHARS
            else base.persona
        ),
        fragments=tuple(
            replace(fragment, text=texts.get(fragment.key, fragment.text))
            for fragment in base.fragments
        ),
    )


def parse_shared(raw: Any, source: str) -> tuple[LoreFragment, ...]:
    """Validate one decoded canonical (English) shared world-knowledge file."""
    if not isinstance(raw, dict) or raw.get("schema") != 1 or raw.get("kind") != "shared":
        raise PresetLoreError(f"{source}: expected an object with schema 1 and kind shared")
    fragments = raw.get("fragments")
    if not isinstance(fragments, list):
        raise PresetLoreError(f"{source}: fragments must be a list")
    return tuple(_fragment(item, source, kind="world") for item in fragments)


@lru_cache(maxsize=8)
def load_shared(
    locale: str = "en",
    directory: Path = LORE_DIRECTORY,
) -> tuple[LoreFragment, ...]:
    """Return the shared world knowledge in ``locale`` (English fallback per item).

    Files are read in name order; fragment ids must be unique across them.
    """
    shared_dir = directory / SHARED_DIRECTORY_NAME
    if not shared_dir.is_dir():
        return ()
    entities = _canon_entities(directory)
    fragments: list[LoreFragment] = []
    for path in sorted(shared_dir.glob("*.json")):
        source = f"{SHARED_DIRECTORY_NAME}/{path.name}"
        parsed = parse_shared(json.loads(path.read_text(encoding="utf-8")), source)
        if entities is not None:
            for fragment in parsed:
                unknown = [ref for ref in fragment.refs if ref not in entities]
                if unknown:
                    raise PresetLoreError(
                        f"{source}: fragment {fragment.key} refs unknown canon {unknown}"
                    )
        if locale != "en" and locale in STORY_LOCALES:
            translated = directory / locale / SHARED_DIRECTORY_NAME / path.name
            if translated.exists():
                texts = translated_texts(
                    json.loads(translated.read_text(encoding="utf-8")),
                    f"{locale}/{source}",
                )
                parsed = tuple(
                    replace(fragment, text=texts.get(fragment.key, fragment.text))
                    for fragment in parsed
                )
        fragments.extend(parsed)
    keys = [fragment.key for fragment in fragments]
    if len(keys) != len(set(keys)):
        raise PresetLoreError(f"{SHARED_DIRECTORY_NAME}: duplicate fragment ids")
    return tuple(fragments)


@lru_cache(maxsize=8)
def load_presets(
    locale: str = "en",
    directory: Path = LORE_DIRECTORY,
) -> dict[str, PresetStory]:
    """Return every shipped preset story for ``locale``, keyed by preset id.

    Every preset's fragments end with the shared world knowledge
    (:func:`load_shared`) as ``kind="world"`` items.
    """
    presets: dict[str, PresetStory] = {}
    entities = _canon_entities(directory)
    world = load_shared(locale, directory)
    for path in sorted(directory.glob("*.json")):
        if path.name in _RESERVED_FILES:
            continue
        preset = parse_preset(json.loads(path.read_text(encoding="utf-8")), path.name)
        if preset.preset_id != path.stem:
            raise PresetLoreError(f"{path.name}: id must match the file name")
        if entities is not None:
            for fragment in preset.fragments:
                unknown = [ref for ref in fragment.refs if ref not in entities]
                if unknown:
                    raise PresetLoreError(
                        f"{path.name}: fragment {fragment.key} refs unknown canon {unknown}"
                    )
        if locale != "en" and locale in STORY_LOCALES:
            translated = directory / locale / path.name
            if translated.exists():
                preset = apply_translation(
                    preset,
                    json.loads(translated.read_text(encoding="utf-8")),
                    f"{locale}/{path.name}",
                )
        own_keys = {fragment.key for fragment in preset.fragments}
        clashes = sorted(own_keys & {fragment.key for fragment in world})
        if clashes:
            raise PresetLoreError(f"{path.name}: fragment ids clash with shared lore {clashes}")
        presets[preset.preset_id] = replace(preset, fragments=(*preset.fragments, *world))
    return presets


def get_preset(preset_id: str, locale: str = "en") -> PresetStory | None:
    """Return one shipped preset story in ``locale``, or ``None`` when unknown."""
    return load_presets(locale).get(preset_id)


__all__ = [
    "LORE_DIRECTORY",
    "SHARED_DIRECTORY_NAME",
    "PresetLoreError",
    "apply_translation",
    "get_preset",
    "load_presets",
    "load_shared",
    "parse_preset",
    "parse_shared",
    "translated_texts",
]
