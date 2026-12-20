"""Code mode: the one ``run_code`` tool the provider is offered.

The model writes Python that runs in a sandbox (Monty, Pydantic's Rust Python
interpreter, in worker subprocesses) and reaches every other tool through
three async host functions: ``search_tools``, ``get_tools``, and
``call_tool``. The name, the single ``code`` argument, the awaited host
functions, and the ``{"output", "result"}`` result follow pydantic-ai-harness
code mode, so a model trained on one knows the other.

Each ``run_code`` call starts a fresh interpreter: nothing persists between
calls. A nested call that needs the person's approval suspends the sandbox;
its dump is stored on the owner-only approval row and restored in a fresh
worker once the person decides (see ``AgentService``). This module is pure:
the definition, the limits, the sandbox's wire types, the stored state, and
the rendering of results.
"""

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from app.module.agent.domain.xml_domain import clip, xml_text

RUN_CODE_NAME = "run_code"
SEARCH_TOOLS_FUNCTION = "search_tools"
GET_TOOLS_FUNCTION = "get_tools"
CALL_TOOL_FUNCTION = "call_tool"
HOST_FUNCTIONS = frozenset({SEARCH_TOOLS_FUNCTION, GET_TOOLS_FUNCTION, CALL_TOOL_FUNCTION})

# The longest program the model may send by default (about 1,000 lines).
CODE_MAX_CHARS = 100_000
# Printed output kept per run (the rest is dropped and the cut is reported).
OUTPUT_MAX_CHARS = 64_000
# The largest sandbox dump an approval may store; a bigger heap cannot wait.
SNAPSHOT_MAX_BYTES = 16 * 1024 * 1024
# A traceback or sandbox diagnostic the model reads, at most.
ERROR_MAX_CHARS = 4_000
# A failed nested call's message raised in the sandbox, at most.
NESTED_ERROR_MAX_CHARS = 4_000
# The UI copy of the output and the result on the step card (the code is kept whole).
UI_OUTPUT_CHARS = 8_000
UI_RESULT_CHARS = 4_000
# How deep a returned value is converted before it becomes its repr.
_VALUE_MAX_DEPTH = 20

# The stored state key on an approval's ``resume_state``.
STATE_KEY = "run_code"

ErrorKind = Literal["syntax", "runtime", "timeout", "memory", "crashed", "busy", "limit"]
ERROR_CODES: Mapping[str, str] = {
    "syntax": "code_syntax_error",
    "runtime": "code_runtime_error",
    "timeout": "code_timeout",
    "memory": "code_memory_limit",
    "crashed": "code_sandbox_crashed",
    "busy": "code_sandbox_busy",
    "limit": "code_limit_exceeded",
}


@dataclass(frozen=True, slots=True)
class CodeLimits:
    """Per-run sandbox limits (``APSOR_AGENT_CODE_*``)."""

    max_duration_seconds: float = 30.0
    max_memory_bytes: int = 256 * 1024 * 1024
    max_tool_calls: int = 100
    max_output_chars: int = OUTPUT_MAX_CHARS
    max_snapshot_bytes: int = SNAPSHOT_MAX_BYTES
    max_code_chars: int = CODE_MAX_CHARS


def run_code_description(limits: CodeLimits, search_limit: int = 10) -> str:
    """The tool's description: what it does and how to use it, never its errors.

    It is fixed for a deployment's limits, so the cached prefix stays stable.
    """
    memory_mib = max(1, limits.max_memory_bytes // (1024 * 1024))
    duration = f"{limits.max_duration_seconds:g}"
    return (
        "Run Python to use your tools. Every tool is reached only through three "
        "async functions that you await in the code:\n"
        "\n"
        f"async def search_tools(query: str, limit: int = {search_limit}) -> list[dict]:\n"
        '    """Tools for what you want to do, best first: [{"id", "purpose"}, ...]."""\n'
        "async def get_tools(ids: list[str]) -> list[dict]:\n"
        '    """Each tool\'s full description and JSON parameter schema."""\n'
        "async def call_tool(id: str, arguments: dict) -> str:\n"
        '    """Run one tool by id and return its result text."""\n'
        "\n"
        "Read a tool with get_tools before its first call. A failed call raises an "
        "exception that explains why, which the code may catch. A call that needs "
        "the person's approval waits for their decision. Example:\n"
        "\n"
        'print(await search_tools("read a file"))\n'
        'tools = await get_tools(["read_file"])\n'
        'print(tools[0]["parameters"])\n'
        'text = await call_tool("read_file", {"file_id": 12})\n'
        "import re\n"
        'hits = [line for line in text.splitlines() if re.search(r"budget|\\d{4}-\\d{2}", line)]\n'
        "print(hits[:20])\n"
        "\n"
        "Independent calls run together with asyncio.gather(...). print() only what "
        "you need: filter large results in code (re, fields) rather than printing "
        "them whole. The value of a final expression is returned too. Each run "
        "starts fresh, so variables do not carry over to the next run_code. There "
        "is no file system, network, or environment; json, re, math, datetime, "
        "collections, and asyncio are available. One run may use "
        f"{duration} seconds of execution, {memory_mib} MiB of memory, and "
        f"{limits.max_tool_calls} tool calls."
    )


def run_code_definition(limits: CodeLimits, search_limit: int = 10) -> dict[str, Any]:
    """The OpenAI-style definition of ``run_code``, the only tool sent."""
    return {
        "type": "function",
        "function": {
            "name": RUN_CODE_NAME,
            "description": run_code_description(limits, search_limit),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": limits.max_code_chars,
                        "description": "Python source; await works at the top level.",
                    }
                },
                "required": ["code"],
            },
        },
    }


def code_argument(
    arguments: Mapping[str, Any], parse_error: str | None, max_chars: int
) -> str | None:
    """The program of a well-formed ``run_code`` call, else ``None``."""
    if parse_error is not None:
        return None
    if set(arguments) != {"code"}:
        return None
    code = arguments.get("code")
    if not isinstance(code, str) or not code.strip() or len(code) > max_chars:
        return None
    return code


def invalid_code_argument(max_chars: int) -> str:
    """The error of a malformed ``run_code`` call."""
    return f"run_code takes one argument, code: Python source of 1 to {max_chars} characters."


# -- the sandbox's wire types --------------------------------------------------


@dataclass(frozen=True, slots=True)
class SandboxCall:
    """One host function call the sandbox made (``call_id`` is the sandbox's)."""

    call_id: int
    function: str
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HostValue:
    """Resume the call with this return value."""

    value: Any


@dataclass(frozen=True, slots=True)
class HostError:
    """Raise this exception in the sandbox at the call."""

    exc_type: str
    message: str


HostAnswer = HostValue | HostError


@dataclass(frozen=True, slots=True)
class HostDefer:
    """The call waits for the person: the sandbox is suspended at it."""


@dataclass(frozen=True, slots=True)
class SandboxOutcome:
    """Where a run of the sandbox stopped.

    ``complete``: the program ended (``result`` is its final expression when
    ``has_result``). ``error``: it raised or hit a limit (``error_kind`` and
    the diagnostic ``error``). ``suspended``: every task waits on a deferred
    call; ``snapshot`` restores it and ``deferred`` lists those calls in call
    order. ``output`` is everything printed so far, the earlier runs included.
    """

    status: Literal["complete", "error", "suspended"]
    output: str = ""
    output_truncated: bool = False
    result: Any = None
    has_result: bool = False
    error_kind: ErrorKind | None = None
    error: str | None = None
    snapshot: bytes | None = None
    deferred: tuple[SandboxCall, ...] = ()


# -- the stored state of a suspended run --------------------------------------


@dataclass(frozen=True, slots=True)
class DeferredCall:
    """A nested call waiting for the person, with what its card shows."""

    sandbox_call_id: int
    call_id: str
    name: str
    tool_id: str
    arguments: dict[str, Any]
    preview: dict[str, Any]

    def to_data(self) -> dict[str, Any]:
        return {
            "sandbox_call_id": self.sandbox_call_id,
            "call_id": self.call_id,
            "name": self.name,
            "tool_id": self.tool_id,
            "arguments": self.arguments,
            "preview": self.preview,
        }

    @classmethod
    def from_data(cls, value: object) -> "DeferredCall | None":
        if not isinstance(value, Mapping):
            return None
        sandbox_call_id = value.get("sandbox_call_id")
        arguments = value.get("arguments")
        preview = value.get("preview")
        texts = [value.get(key) for key in ("call_id", "name", "tool_id")]
        if (
            not isinstance(sandbox_call_id, int)
            or not isinstance(arguments, Mapping)
            or not isinstance(preview, Mapping)
            or not all(isinstance(text, str) for text in texts)
        ):
            return None
        return cls(
            sandbox_call_id=sandbox_call_id,
            call_id=str(texts[0]),
            name=str(texts[1]),
            tool_id=str(texts[2]),
            arguments=dict(arguments),
            preview=dict(preview),
        )


@dataclass(frozen=True, slots=True)
class CodeRunState:
    """What a suspended ``run_code`` needs to continue, besides its dump.

    ``waiting`` is the deferred call the approval row asks about; ``deferred``
    the others still waiting, asked one at a time after it. The counters keep
    the run's tool-call budget and nested call ids across the pause.
    """

    call_id: str
    code: str
    output: str
    output_truncated: bool
    host_calls: int
    ordinal: int
    elapsed_ms: int
    share: int
    waiting: DeferredCall
    deferred: tuple[DeferredCall, ...] = ()
    image_ref: dict[str, Any] | None = None
    images_omitted: int = 0

    def to_data(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "code": self.code,
            "output": self.output,
            "output_truncated": self.output_truncated,
            "host_calls": self.host_calls,
            "ordinal": self.ordinal,
            "elapsed_ms": self.elapsed_ms,
            "share": self.share,
            "waiting": self.waiting.to_data(),
            "deferred": [item.to_data() for item in self.deferred],
            "image_ref": self.image_ref,
            "images_omitted": self.images_omitted,
        }

    @classmethod
    def from_data(cls, value: object) -> "CodeRunState | None":
        if not isinstance(value, Mapping):
            return None
        waiting = DeferredCall.from_data(value.get("waiting"))
        raw_deferred = value.get("deferred")
        deferred = (
            [DeferredCall.from_data(item) for item in raw_deferred]
            if isinstance(raw_deferred, list)
            else []
        )
        image_ref = value.get("image_ref")
        call_id, code, output = (value.get(key) for key in ("call_id", "code", "output"))
        numbers = [value.get(key) for key in ("host_calls", "ordinal", "elapsed_ms", "share")]
        if (
            waiting is None
            or any(item is None for item in deferred)
            or not isinstance(call_id, str)
            or not isinstance(code, str)
            or not isinstance(output, str)
            or not all(isinstance(number, int) for number in numbers)
        ):
            return None
        omitted = value.get("images_omitted")
        return cls(
            call_id=call_id,
            code=code,
            output=output,
            output_truncated=bool(value.get("output_truncated")),
            host_calls=int(numbers[0] or 0),
            ordinal=int(numbers[1] or 0),
            elapsed_ms=int(numbers[2] or 0),
            share=max(1, int(numbers[3] or 1)),
            waiting=waiting,
            deferred=tuple(item for item in deferred if item is not None),
            image_ref=dict(image_ref) if isinstance(image_ref, Mapping) else None,
            images_omitted=int(omitted) if isinstance(omitted, int) else 0,
        )


def nested_call_id(parent_call_id: str, ordinal: int) -> str:
    """The id of a run's ``ordinal``-th tool call (1-based)."""
    return f"{parent_call_id}#{ordinal}"


# -- values crossing the boundary -----------------------------------------------


def json_value(value: Any, depth: int = 0) -> Any:
    """A JSON-safe copy of a value the sandbox returned.

    Containers are converted recursively (tuples and sets as lists, mapping
    keys as strings), dates as ISO text, non-finite floats as text, and any
    other object as its ``repr``.
    """
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    if depth >= _VALUE_MAX_DEPTH:
        return repr(value)
    if isinstance(value, Mapping):
        return {str(key): json_value(item, depth + 1) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [json_value(item, depth + 1) for item in value]
    if isinstance(value, set | frozenset):
        items = [json_value(item, depth + 1) for item in value]
        return sorted(items, key=repr)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, bytes):
        return repr(value)
    return repr(value)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


def render_result(
    *,
    output: str,
    output_truncated: bool,
    has_result: bool,
    result: Any,
    error: str | None,
    max_chars: int,
    notes: Sequence[str] = (),
) -> str:
    """The provider-facing ``run_code`` result: one escaped JSON object.

    ``{"output": ...}`` with ``"result"`` when the program ended on a non-None
    expression, ``"error"`` when it failed, and ``{}`` when there is nothing
    to show. A result that does not fit ``max_chars`` keeps the start of the
    output and the result, and says how much was cut.
    """
    body: dict[str, Any] = {}
    if output:
        body["output"] = output
    if has_result and result is not None:
        body["result"] = json_value(result)
    if error:
        body["error"] = clip(error, ERROR_MAX_CHARS)
    notes = list(notes)
    if output_truncated:
        notes.append(
            f"Printed output past {OUTPUT_MAX_CHARS} characters was dropped; print less at a time."
        )
    if notes:
        body["notes"] = notes
    text = xml_text(_dumps(body))
    if len(text) <= max_chars:
        return text
    # Too long for the step's tool-result budget: give the result at most a
    # quarter as text, then the output what is left, cut at the end.
    if "result" in body:
        result_text = _dumps(body["result"])
        if len(result_text) > max_chars // 4:
            body["result"] = clip(result_text, max(0, max_chars // 4))
    for _attempt in range(4):
        text = xml_text(_dumps(body))
        overflow = len(text) - max_chars
        if overflow <= 0:
            return text
        current = str(body.get("output", ""))
        if not current:
            break
        keep = max(0, len(current) - overflow - 200)
        body["output"] = current[:keep]
        cut = len(current) - keep
        body["notes"] = [
            *notes,
            f"The last {cut} characters of the output did not fit in this result; "
            "print less, or print parts in separate runs.",
        ]
    return xml_text(clip(_dumps(body), max(0, max_chars // 2)))


def ui_result(value: Any) -> str:
    """The step card's copy of a final value."""
    return clip(_dumps(json_value(value)), UI_RESULT_CHARS)


def nested_error_message(tool_id: str, content: str) -> str:
    """The message of the exception a failed nested call raises in the sandbox."""
    return clip(f"{tool_id}: {content}", NESTED_ERROR_MAX_CHARS)


__all__ = [
    "CALL_TOOL_FUNCTION",
    "CODE_MAX_CHARS",
    "ERROR_CODES",
    "GET_TOOLS_FUNCTION",
    "HOST_FUNCTIONS",
    "OUTPUT_MAX_CHARS",
    "RUN_CODE_NAME",
    "SEARCH_TOOLS_FUNCTION",
    "SNAPSHOT_MAX_BYTES",
    "STATE_KEY",
    "UI_OUTPUT_CHARS",
    "CodeLimits",
    "CodeRunState",
    "DeferredCall",
    "ErrorKind",
    "HostAnswer",
    "HostDefer",
    "HostError",
    "HostValue",
    "SandboxCall",
    "SandboxOutcome",
    "code_argument",
    "invalid_code_argument",
    "json_value",
    "nested_call_id",
    "nested_error_message",
    "render_result",
    "run_code_definition",
    "run_code_description",
    "ui_result",
]
