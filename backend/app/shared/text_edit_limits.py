"""Limits of the agent's ``text_edit`` tool, shared by the tool schema and the writer.

The agent slice states them in the model-facing tool description and argument
schema; the knowledge slice enforces them. One definition keeps the two equal.
"""

# Plain-text formats the agent may create or edit. Every one is also a File
# Library text format, so an edited file is decoded, chunked, and searched like
# an uploaded one. ``.env`` is deliberately absent: the library treats it as a
# secrets file and masks its previews.
TEXT_EDIT_EXTENSIONS: tuple[str, ...] = (
    ".md",
    ".markdown",
    ".txt",
    ".csv",
    ".json",
    ".jsonl",
    ".toml",
    ".ini",
    ".log",
    ".html",
    ".htm",
    ".svg",
    ".xml",
    ".css",
    ".js",
    ".yaml",
    ".yml",
)
# The resulting file (and the current file it is read from) may be at most this
# many UTF-8 bytes. It is far below the text-upload limit because the model must
# be able to quote what it replaces inside one tool call.
TEXT_EDIT_MAX_BYTES = 512 * 1024
# A single old_str or new_str argument: never more characters than the file
# may hold bytes.
TEXT_EDIT_ARG_MAX_CHARS = TEXT_EDIT_MAX_BYTES
