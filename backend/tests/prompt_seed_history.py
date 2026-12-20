"""The seeded prompt sections as they stood before archive-agent-v36.

Migration ``c4d7e2a9f1b3`` condensed the seeded sections. Tests of earlier
seeded-prompt migrations check the lines those migrations wrote, so they read
the previous bodies frozen in that migration instead of the current defaults.
"""

import importlib.util
from pathlib import Path
from types import ModuleType

BACKEND = Path(__file__).resolve().parents[1]
CONDENSE_MIGRATION = "alembic/versions/c4d7e2a9f1b3_condensed_prompt_search_tools_first.py"


def condense_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "prompt_v36_migration", BACKEND / CONDENSE_MIGRATION
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def v35_sections() -> list[dict[str, str]]:
    """The four seeded sections (title, body) of archive-agent-v35, in order."""
    return [
        {"title": title, "body": previous} for title, previous, _ in condense_migration()._SECTIONS
    ]
