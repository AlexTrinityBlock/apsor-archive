"""The host side of ``run_code``: the three functions a program calls.

``CodeModeHost`` answers the sandbox's host calls through the same paths the
retired meta tools used: ``search_tools`` and ``get_tools`` read the run's
searchable tools through ``ToolSearchService``; ``call_tool`` resolves the id
exactly like the old ``call_tool`` unwrap (a built-in name, or
``mcp.<server>.<tool>`` as ``mcp(server, tool, arguments)``), plans it like a
direct call (validation, the approval decision, file-change and Google
previews), and runs it through the tool registry with the run's budgets,
permissions, and owner sessions. Every host call is recorded as a nested step
(``#n`` call ids) so the chat shows its usual card under the ``run_code``
card; the provider sees only ``run_code`` and its result.

A call that needs the person's approval is deferred; the sandbox suspends
when every task waits on one, and the service stores the dump and asks for
the first deferred call (``CodeRunState``).
"""

import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from app.module.agent.domain.agent_domain import ToolOutcome
from app.module.agent.domain.run_code_domain import (
    ERROR_CODES,
    GET_TOOLS_FUNCTION,
    RUN_CODE_NAME,
    SEARCH_TOOLS_FUNCTION,
    UI_OUTPUT_CHARS,
    CodeLimits,
    CodeRunState,
    DeferredCall,
    HostAnswer,
    HostDefer,
    HostError,
    HostValue,
    SandboxCall,
    SandboxOutcome,
    nested_call_id,
    nested_error_message,
    render_result,
    ui_result,
)
from app.module.agent.domain.tool_image_domain import TOOL_IMAGE_DATA_KEY
from app.module.agent.domain.tool_search_domain import (
    QUERY_MAX_CHARS,
    SEARCH_TOOLS_LIMIT_MAX,
    Ranking,
    ToolEntry,
    Unwrapped,
    render_search,
)
from app.module.agent.domain.xml_domain import clip
from app.module.agent.protocol.chat_generator_protocol import ChatToolCall
from app.module.agent.protocol.code_sandbox_protocol import CodeSandboxProtocol, PreparedCall
from app.module.agent.service.tool_registry import TOOL_ARGUMENT_ERROR_CODES

# The most tool ids one get_tools call reads inside a program.
GET_TOOLS_MAX_IDS = 20
# Error codes a program sees as ValueError (bad arguments) or LookupError
# (no such tool); every other failed call is a RuntimeError.
_LOOKUP_ERROR_CODES = frozenset({"unknown_tool"})
SANDBOX_UNAVAILABLE = "The code sandbox is not available in this deployment."


@dataclass(frozen=True, slots=True)
class CallPlan:
    """How one tool call proceeds before it runs.

    ``outcome`` settles it without running (invalid arguments, a file change
    that would fail); ``approval`` holds the validated arguments of a call the
    person must approve, with its card's ``preview``; ``approved`` marks a call
    the backend itself authorizes (no human gate for it in this run).
    ``auto_approved`` names why a call that normally asks runs without a card
    (``schedule``: the run's schedule opted in); its stored result records it.
    """

    outcome: ToolOutcome | None = None
    approval: dict[str, Any] | None = None
    preview: dict[str, Any] | None = None
    approved: bool = False
    auto_approved: str | None = None


@dataclass(frozen=True, slots=True)
class NestedCall:
    """One host call of a program, recorded as its own step."""

    call: ChatToolCall
    outcome: ToolOutcome
    ordinal: int


@dataclass
class CodeRun:
    """A ``run_code`` call after the sandbox stopped.

    ``outcome`` is its result, or ``None`` while it waits for the person
    (``state`` and ``snapshot`` are then set). ``nested`` are the steps made
    in this stretch of the run, in call order.
    """

    call: ChatToolCall
    outcome: ToolOutcome | None
    nested: list[NestedCall] = field(default_factory=list)
    state: CodeRunState | None = None
    snapshot: bytes | None = None


@dataclass(frozen=True)
class CodeModePort:
    """What the host needs from the agent service, as bound callables."""

    search: Callable[[str, int], Awaitable[tuple[list[ToolEntry], Ranking, bool]]]
    describe: Callable[[Sequence[str]], Awaitable[list[dict[str, Any]]]]
    resolve: Callable[[str, Any], Awaitable[Unwrapped]]
    plan: Callable[[ChatToolCall], Awaitable[CallPlan]]
    execute: Callable[[ChatToolCall, bool, int], Awaitable[ToolOutcome]]
    # The outcome a call that needs approval gets where nobody can be asked.
    unapprovable: Callable[[str], ToolOutcome]
    search_limit: int


def exception_type(error_code: str | None) -> str:
    """The Python exception a failed nested call raises in the sandbox."""
    if error_code == "invalid_tool_arguments" or error_code in TOOL_ARGUMENT_ERROR_CODES:
        return "ValueError"
    if error_code in _LOOKUP_ERROR_CODES:
        return "LookupError"
    if (error_code or "").endswith("_rejected"):
        return "PermissionError"
    return "RuntimeError"


def nested_answer(tool_id: str, outcome: ToolOutcome, *, rejected: bool = False) -> HostAnswer:
    """The value or exception a program receives for one tool outcome."""
    if outcome.status != "error":
        return HostValue(outcome.content)
    exc_type = "PermissionError" if rejected else exception_type(outcome.error_code)
    return HostError(exc_type, nested_error_message(tool_id, outcome.content))


def with_auto_approved(outcome: ToolOutcome, reason: str) -> ToolOutcome:
    """Mark a stored result whose call ran without the person's approval card."""
    return replace(outcome, data={**outcome.data, "auto_approved": reason})


def _raw(arguments: Mapping[str, Any]) -> str:
    return json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


class CodeModeHost:
    """Answer one ``run_code`` program's host calls and record them."""

    def __init__(
        self,
        port: CodeModePort,
        *,
        parent: ChatToolCall,
        limits: CodeLimits,
        share: int,
        allow_approval: bool,
        host_calls: int = 0,
        ordinal: int = 0,
        deferred: Sequence[DeferredCall] = (),
        image_ref: dict[str, Any] | None = None,
        images_omitted: int = 0,
    ) -> None:
        self.port = port
        self.parent = parent
        self.limits = limits
        self.share = share
        self.allow_approval = allow_approval
        self.host_calls = host_calls
        self.ordinal = ordinal
        self.deferred: dict[int, DeferredCall] = {item.sandbox_call_id: item for item in deferred}
        self.nested: list[NestedCall] = []
        self.image_ref = image_ref
        self.images_omitted = images_omitted

    # -- the protocol ---------------------------------------------------------

    async def prepare(self, call: SandboxCall) -> PreparedCall:
        self.host_calls += 1
        if self.host_calls > self.limits.max_tool_calls:
            return HostError(
                "RuntimeError",
                f"This run reached its limit of {self.limits.max_tool_calls} tool calls; "
                "continue in a new run_code.",
            )
        try:
            if call.function == SEARCH_TOOLS_FUNCTION:
                return self._search(call)
            if call.function == GET_TOOLS_FUNCTION:
                return self._get(call)
            return await self._call(call)
        except _ArgumentError as error:
            return HostError("TypeError", str(error))

    # -- search_tools and get_tools ---------------------------------------------

    def _search(self, call: SandboxCall) -> PreparedCall:
        values = _bind(call, ("query", "limit"), required=1)
        query, limit = values.get("query"), values.get("limit", self.port.search_limit)
        if not isinstance(query, str) or not " ".join(query.split()):
            return HostError("ValueError", "search_tools needs a query: what you want to do.")
        query = " ".join(query.split())
        if len(query) > QUERY_MAX_CHARS:
            return HostError("ValueError", f"query is longer than {QUERY_MAX_CHARS} characters.")
        if isinstance(limit, bool) or not isinstance(limit, int):
            return HostError("TypeError", "limit must be a whole number.")
        if not 1 <= limit <= SEARCH_TOOLS_LIMIT_MAX:
            return HostError("ValueError", f"limit must be from 1 to {SEARCH_TOOLS_LIMIT_MAX}.")
        ordinal = self._next_ordinal()
        arguments: dict[str, Any] = {"query": query, "limit": limit}

        async def run() -> HostAnswer:
            started = time.perf_counter()
            hits, ranking, more = await self.port.search(query, limit)
            _content, data = render_search(query, hits, ranking, more=more)
            value = [_hit_value(hit) for hit in hits]
            outcome = ToolOutcome(
                content="",
                data={**data, "status": "ok", "duration_ms": _elapsed_ms(started)},
            )
            self._record(SEARCH_TOOLS_FUNCTION, arguments, outcome, ordinal)
            return HostValue(value)

        return run

    def _get(self, call: SandboxCall) -> PreparedCall:
        ids = _bind(call, ("ids",), required=1).get("ids")
        if isinstance(ids, str):
            ids = [ids]
        if (
            not isinstance(ids, list | tuple)
            or not 1 <= len(ids) <= GET_TOOLS_MAX_IDS
            or not all(isinstance(item, str) for item in ids)
        ):
            return HostError(
                "ValueError",
                f"get_tools takes ids: a list of 1 to {GET_TOOLS_MAX_IDS} tool ids as "
                "search_tools returned them.",
            )
        wanted = [str(item) for item in ids]
        ordinal = self._next_ordinal()

        async def run() -> HostAnswer:
            started = time.perf_counter()
            values = await self.port.describe(wanted)
            outcome = ToolOutcome(
                content="",
                data={
                    "tool": GET_TOOLS_FUNCTION,
                    "tools": [
                        {
                            "id": str(value.get("id", "")),
                            "source": "unknown"
                            if "error" in value
                            else str(value.get("source", "builtin")),
                        }
                        for value in values
                    ],
                    "status": "ok",
                    "duration_ms": _elapsed_ms(started),
                },
            )
            self._record(GET_TOOLS_FUNCTION, {"ids": wanted}, outcome, ordinal)
            return HostValue(values)

        return run

    # -- call_tool --------------------------------------------------------------

    async def _call(self, call: SandboxCall) -> PreparedCall:
        values = _bind(call, ("id", "arguments"), required=1)
        tool_id = values.get("id")
        if not isinstance(tool_id, str):
            return HostError("TypeError", "call_tool needs id: a tool id from search_tools.")
        arguments = values.get("arguments", {})
        unwrapped = await self.port.resolve(tool_id, arguments)
        if unwrapped.name is None or unwrapped.arguments is None:
            return HostError(
                exception_type(unwrapped.error_code),
                unwrapped.error or "call_tool could not resolve this id.",
            )
        ordinal = self._next_ordinal()
        nested = ChatToolCall(
            call_id=nested_call_id(self.parent.call_id, ordinal),
            name=unwrapped.name,
            arguments=unwrapped.arguments,
            raw_arguments=_raw(unwrapped.arguments),
        )
        plan = await self.port.plan(nested)
        if plan.outcome is not None:
            self._record_call(nested, plan.outcome, ordinal)
            return nested_answer(tool_id, plan.outcome)
        if plan.approval is not None:
            if not self.allow_approval:
                outcome = self.port.unapprovable(nested.name)
                self._record_call(nested, outcome, ordinal)
                return HostError("PermissionError", nested_error_message(tool_id, outcome.content))
            self.deferred[call.call_id] = DeferredCall(
                sandbox_call_id=call.call_id,
                call_id=nested.call_id,
                name=nested.name,
                tool_id=tool_id,
                arguments=plan.approval,
                preview=plan.preview or {},
            )
            return HostDefer()

        if plan.auto_approved is not None and not self.allow_approval:
            # Where nobody could have been asked (the compaction turn), a call
            # that normally asks is not run on the schedule's opt-in either.
            outcome = self.port.unapprovable(nested.name)
            self._record_call(nested, outcome, ordinal)
            return HostError("PermissionError", nested_error_message(tool_id, outcome.content))

        async def run() -> HostAnswer:
            outcome = await self.port.execute(nested, plan.approved, self.share)
            if plan.auto_approved is not None:
                outcome = with_auto_approved(outcome, plan.auto_approved)
            self._record_call(nested, outcome, ordinal)
            return nested_answer(tool_id, outcome)

        return run

    # -- records ----------------------------------------------------------------

    def _next_ordinal(self) -> int:
        self.ordinal += 1
        return self.ordinal

    def _record(
        self,
        name: str,
        arguments: dict[str, Any],
        outcome: ToolOutcome,
        ordinal: int,
    ) -> None:
        call = ChatToolCall(
            call_id=nested_call_id(self.parent.call_id, ordinal),
            name=name,
            arguments=arguments,
            raw_arguments=_raw(arguments),
        )
        self._record_call(call, outcome, ordinal)

    def _record_call(self, call: ChatToolCall, outcome: ToolOutcome, ordinal: int) -> None:
        self.nested.append(NestedCall(call=call, outcome=self.take_image(outcome), ordinal=ordinal))

    def take_image(self, outcome: ToolOutcome) -> ToolOutcome:
        """Move a nested result's image onto the run's own result.

        The provider sees only ``run_code``'s result, so the first image a
        program's calls return is attached there; later ones are counted.
        """
        ref = outcome.data.get(TOOL_IMAGE_DATA_KEY)
        if not isinstance(ref, dict):
            return outcome
        if self.image_ref is None:
            self.image_ref = ref
        else:
            self.images_omitted += 1
        data = {key: value for key, value in outcome.data.items() if key != TOOL_IMAGE_DATA_KEY}
        return replace(outcome, data=data)

    def taken(self) -> list[NestedCall]:
        """The recorded steps in call order; the record starts over."""
        nested = sorted(self.nested, key=lambda item: item.ordinal)
        self.nested = []
        return nested


class _ArgumentError(Exception):
    """A host function called with arguments that do not bind."""


def _bind(call: SandboxCall, names: Sequence[str], *, required: int) -> dict[str, Any]:
    """Bind a call's positional and keyword arguments like a Python signature."""
    function = call.function
    if len(call.args) > len(names):
        raise _ArgumentError(
            f"{function}() takes at most {len(names)} arguments ({len(call.args)} given)."
        )
    values: dict[str, Any] = dict(zip(names, call.args, strict=False))
    for key, value in call.kwargs.items():
        if key not in names:
            raise _ArgumentError(f"{function}() got an unexpected keyword argument {key!r}.")
        if key in values:
            raise _ArgumentError(f"{function}() got multiple values for argument {key!r}.")
        values[key] = value
    missing = [name for name in names[:required] if name not in values]
    if missing:
        raise _ArgumentError(f"{function}() is missing the argument {missing[0]!r}.")
    return values


def _hit_value(hit: ToolEntry) -> dict[str, Any]:
    value: dict[str, Any] = {"id": hit.id, "purpose": hit.purpose}
    if hit.source == "mcp":
        value["source"] = "mcp"
        value["runs"] = hit.runs or "after_approval"
    return value


# -- running and finishing a program --------------------------------------------


async def run_program(
    sandbox: CodeSandboxProtocol | None,
    host: CodeModeHost,
    code: str,
) -> SandboxOutcome:
    """Run a program, or report that no sandbox exists."""
    if sandbox is None:
        return SandboxOutcome(status="error", error_kind="crashed", error=SANDBOX_UNAVAILABLE)
    return await sandbox.run(code, host, host.limits)


def finish(
    host: CodeModeHost,
    sandboxed: SandboxOutcome,
    *,
    code: str,
    started: float,
    elapsed_ms: int,
    max_chars: int,
) -> CodeRun:
    """Turn the sandbox's stop into the run's result, or its stored pause."""
    nested = host.taken()
    duration_ms = elapsed_ms + _elapsed_ms(started)
    if sandboxed.status == "suspended" and sandboxed.snapshot is not None:
        waiting = [
            host.deferred[call.call_id]
            for call in sandboxed.deferred
            if call.call_id in host.deferred
        ]
        if waiting:
            state = CodeRunState(
                call_id=host.parent.call_id,
                code=code,
                output=sandboxed.output,
                output_truncated=sandboxed.output_truncated,
                host_calls=host.host_calls,
                ordinal=host.ordinal,
                elapsed_ms=duration_ms,
                share=host.share,
                waiting=waiting[0],
                deferred=tuple(waiting[1:]),
                image_ref=host.image_ref,
                images_omitted=host.images_omitted,
            )
            return CodeRun(
                call=host.parent,
                outcome=None,
                nested=nested,
                state=state,
                snapshot=sandboxed.snapshot,
            )
        sandboxed = SandboxOutcome(
            status="error",
            output=sandboxed.output,
            output_truncated=sandboxed.output_truncated,
            error_kind="crashed",
            error="The program stopped while waiting on a call the archive no longer knows.",
        )
    return CodeRun(
        call=host.parent,
        outcome=code_outcome(
            sandboxed,
            code=code,
            duration_ms=duration_ms,
            tool_calls=host.host_calls,
            image_ref=host.image_ref,
            images_omitted=host.images_omitted,
            max_chars=max_chars,
        ),
        nested=nested,
    )


def code_outcome(
    sandboxed: SandboxOutcome,
    *,
    code: str,
    duration_ms: int,
    tool_calls: int,
    image_ref: dict[str, Any] | None,
    images_omitted: int,
    max_chars: int,
) -> ToolOutcome:
    """The ``run_code`` result: the model's JSON and the card's data."""
    failed = sandboxed.status != "complete"
    notes: list[str] = []
    if image_ref is not None:
        notes.append("The first image a tool returned is attached to this result.")
    if images_omitted:
        notes.append(
            f"{images_omitted} more image(s) were not attached; read one image per run_code."
        )
    content = render_result(
        output=sandboxed.output,
        output_truncated=sandboxed.output_truncated,
        has_result=sandboxed.has_result and not failed,
        result=sandboxed.result,
        error=sandboxed.error if failed else None,
        max_chars=max_chars,
        notes=notes,
    )
    error_code = ERROR_CODES.get(sandboxed.error_kind or "runtime") if failed else None
    data: dict[str, Any] = {
        "tool": RUN_CODE_NAME,
        "status": "error" if failed else "ok",
        "duration_ms": duration_ms,
        "code": code,
        "output": clip(sandboxed.output, UI_OUTPUT_CHARS),
        "output_truncated": sandboxed.output_truncated,
        "tool_calls": tool_calls,
    }
    if not failed and sandboxed.has_result and sandboxed.result is not None:
        data["result"] = ui_result(sandboxed.result)
    if failed:
        data["error"] = clip(sandboxed.error or "", UI_OUTPUT_CHARS)
        data["error_code"] = error_code
    if image_ref is not None:
        data[TOOL_IMAGE_DATA_KEY] = image_ref
    return ToolOutcome(
        content=content,
        data=data,
        status="error" if failed else "ok",
        error_code=error_code,
    )


def invalid_code_outcome(message: str) -> ToolOutcome:
    """A ``run_code`` call whose arguments are not one program."""
    content = render_result(
        output="",
        output_truncated=False,
        has_result=False,
        result=None,
        error=message,
        max_chars=len(message) * 2 + 64,
    )
    return ToolOutcome(
        content=content,
        data={
            "tool": RUN_CODE_NAME,
            "status": "error",
            "error_code": "invalid_tool_arguments",
            "detail": message,
            "duration_ms": 0,
        },
        status="error",
        error_code="invalid_tool_arguments",
    )


__all__ = [
    "GET_TOOLS_MAX_IDS",
    "CallPlan",
    "CodeModeHost",
    "CodeModePort",
    "CodeRun",
    "NestedCall",
    "code_outcome",
    "exception_type",
    "finish",
    "invalid_code_outcome",
    "nested_answer",
    "run_program",
    "with_auto_approved",
]
