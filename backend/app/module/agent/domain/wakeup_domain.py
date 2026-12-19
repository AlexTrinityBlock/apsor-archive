"""Pure rules for agent wake-ups: what the agent is told, and when it is not woken.

A wake-up hands the agent the terminal state of background work it started.
The provider sees one strict XML block, appended as a new entry (never
rendered into earlier context), followed by one trusted instruction line.
The UI sees the same results in ``data.wakeup`` and renders a divider row,
never the XML.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.module.agent.domain.xml_domain import attributes, xml_text

# ``data.wakeup`` marks a ``pi.user`` entry as a wake-up notification, not
# something the person wrote. Every "real user message" rule checks it.
WAKEUP_DATA_KEY = "wakeup"
# ``ui.notice`` reasons for a wake-up that started no run.
NOTICE_WAKEUP_CAPPED = "wakeup_capped"
NOTICE_WAKEUP_FAILED = "wakeup_failed"

RESULT_TIMED_OUT = "timed_out"
_ERROR_DETAIL_MAX_CHARS = 500

WAKEUP_INSTRUCTION = (
    "Background work you started finished while you were waiting; its result is "
    "above. If anything of the person's original request is left, continue it now. "
    "Otherwise reply briefly with what happened, or stop without calling tools."
)
WAKEUP_MERGED_INSTRUCTION = (
    "Background work you started finished; its result is above. The person has "
    "written to you since it started, so continue their original request only if "
    "it still needs this result; otherwise reply briefly with what happened."
)
WAKEUP_PAUSED_INSTRUCTION = (
    "Background work you started finished while automatic continuation was paused; "
    "its result is above. The person has not asked you to continue yet: use it when "
    "they do."
)


@dataclass(frozen=True)
class WakeupResult:
    """One finished (or timed-out) background job, as the agent and the UI see it."""

    source: str
    status: str
    download_id: int | None = None
    url: str | None = None
    file_id: int | None = None
    path: str | None = None
    file_name: str | None = None
    size_bytes: int | None = None
    mime_type: str | None = None
    error_code: str | None = None
    error_detail: str | None = None

    def to_data(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "status": self.status,
            "download_id": self.download_id,
            "url": self.url,
            "file_id": self.file_id,
            "path": self.path,
            "file_name": self.file_name,
            "size_bytes": self.size_bytes,
            "mime_type": self.mime_type,
            "error_code": self.error_code,
            "error_detail": self.error_detail,
        }


def _int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def result_from_payload(payload: Mapping[str, Any]) -> WakeupResult:
    """Read a wake-up row's payload (written by the producer trigger)."""
    detail = _str(payload.get("error_detail"))
    return WakeupResult(
        source=_str(payload.get("source")) or "download_url",
        status=_str(payload.get("status")) or "failed",
        download_id=_int(payload.get("download_id")),
        url=_str(payload.get("url")),
        file_id=_int(payload.get("file_id")),
        path=_str(payload.get("path")),
        file_name=_str(payload.get("file_name")),
        size_bytes=_int(payload.get("size_bytes")),
        mime_type=_str(payload.get("mime_type")),
        error_code=_str(payload.get("error_code")),
        error_detail=detail[:_ERROR_DETAIL_MAX_CHARS] if detail else None,
    )


def timed_out_result(*, download_id: int, url: str | None, path: str | None) -> WakeupResult:
    """A download still running when the barrier's TTL ran out."""
    return WakeupResult(
        source="download_url",
        status=RESULT_TIMED_OUT,
        download_id=download_id,
        url=url,
        path=path,
        error_code="wakeup_timed_out",
        error_detail=(
            "This download had not finished when the others were delivered; it may "
            "still finish later."
        ),
    )


def render_result(result: WakeupResult) -> str:
    """One ``<background_task_result>`` element; values escaped, empty ones omitted."""
    head: dict[str, object] = {"source": result.source, "status": result.status}
    if result.download_id is not None:
        head["download_id"] = result.download_id
    if result.url:
        head["url"] = result.url
    children: list[str] = []
    if result.status == "ready" and result.file_id is not None:
        file_attrs: dict[str, object] = {"ref": f"file:{result.file_id}"}
        if result.path:
            file_attrs["path"] = result.path
        if result.size_bytes is not None:
            file_attrs["size_bytes"] = result.size_bytes
        if result.mime_type:
            file_attrs["mime_type"] = result.mime_type
        children.append(f"<file{attributes(file_attrs)} />")
    elif result.path:
        children.append(f"<target{attributes({'path': result.path})} />")
    if result.error_code or result.error_detail:
        error_attrs = attributes({"code": result.error_code or "unknown"})
        children.append(f"<error{error_attrs}>{xml_text(result.error_detail or '')}</error>")
    return f"<background_task_result{attributes(head)}>{''.join(children)}</background_task_result>"


def render_notification(results: Sequence[WakeupResult], *, instruction: str) -> str:
    """The provider-facing block: the results, then the trusted instruction."""
    body = "\n".join(render_result(result) for result in results)
    return (
        "<background_work_finished>\n"
        f"{body}\n"
        f"<instruction>{xml_text(instruction)}</instruction>\n"
        "</background_work_finished>"
    )


def wakeup_data(
    *,
    wakeup_ids: Sequence[int],
    origin_run_id: int,
    results: Sequence[WakeupResult],
    merged: bool,
    count: int,
    max_per_chain: int,
) -> dict[str, Any]:
    """The UI-only ``data.wakeup`` object shared by the entry and the notices."""
    return {
        "origin_run_id": origin_run_id,
        "wakeup_ids": list(wakeup_ids),
        "merged": merged,
        "count": count,
        "max_per_chain": max_per_chain,
        "results": [result.to_data() for result in results],
    }


def is_wakeup_entry_data(data: object) -> bool:
    """Whether a ``pi.user`` entry's data marks a wake-up notification."""
    return isinstance(data, Mapping) and isinstance(data.get(WAKEUP_DATA_KEY), Mapping)


__all__ = [
    "NOTICE_WAKEUP_CAPPED",
    "NOTICE_WAKEUP_FAILED",
    "RESULT_TIMED_OUT",
    "WAKEUP_DATA_KEY",
    "WAKEUP_INSTRUCTION",
    "WAKEUP_MERGED_INSTRUCTION",
    "WAKEUP_PAUSED_INSTRUCTION",
    "WakeupResult",
    "is_wakeup_entry_data",
    "render_notification",
    "render_result",
    "result_from_payload",
    "timed_out_result",
    "wakeup_data",
]
