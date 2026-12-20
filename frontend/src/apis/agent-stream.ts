/**
 * Streaming transport for the persistent agent transcript.
 *
 * The generated Orval hook for `POST /agent/conversations/{id}/messages`
 * resolves a normal JSON response, so the browser uses this small fetch client
 * instead: it asks for `text/event-stream`, parses frames as they arrive, and
 * leaves persistence and query refresh to the caller.
 */
import { ApiError } from "./fetch-client";
import { parseSseFrame, readSseStream, type SseFrame } from "./sse";
import {
  getActiveLocale,
  translate,
} from "../app/i18n/translate";

export interface AgentPageContextPayload {
  readonly key: string;
  readonly path: string;
  readonly title: string | null;
  readonly text: string;
}

export interface AgentRunStartData {
  readonly run_id: number;
  readonly user_entry_id: number;
  readonly page_context_entry_id: number | null;
  readonly page_context_attached: boolean;
  readonly resumed: boolean;
  /** `compaction` when the run only writes the agent's handoff note. */
  readonly purpose: "message" | "compaction";
}

export interface AgentMessageStartData {
  readonly entry_id: number | null;
  readonly kind: string;
  readonly role: string | null;
}

export interface AgentMessageDeltaData {
  readonly entry_id: number | null;
  readonly delta: string;
}

export interface AgentReasoningDeltaData {
  readonly entry_id: number | null;
  readonly delta: string;
}

export interface AgentMessageEndData {
  readonly entry_id: number | null;
  readonly usage: Readonly<Record<string, number>>;
  readonly finish_reason: string;
}

export interface AgentToolStartData {
  readonly entry_id: number | null;
  readonly tool_call_id: string;
  /** The `run_code` call whose program made this call, for a nested step. */
  readonly parent_tool_call_id?: string | null;
  readonly name: string;
  readonly arguments: Readonly<Record<string, unknown>>;
  /** The call's 0-based position in its model step, when the server sends it. */
  readonly parallel_index?: number | null;
}

/**
 * One raw JSON-text fragment of a tool call's arguments while the model is
 * still writing them. Display only: fragments concatenate per `call_index`
 * (the call's 0-based position in the current step, the same position the
 * step's `tool_start` events use), and the step's real tool events follow.
 */
export interface AgentToolCallDeltaData {
  readonly call_index: number;
  /** Set on a call's first fragment when the provider names the tool. */
  readonly name: string | null;
  readonly arguments_delta: string;
}

export interface AgentToolEndData {
  readonly entry_id: number | null;
  readonly tool_call_id: string;
  /** The `run_code` call whose program made this call, for a nested step. */
  readonly parent_tool_call_id?: string | null;
  readonly name: string;
  readonly status: string;
  readonly resource: unknown;
  readonly data: Readonly<Record<string, unknown>> | null;
  readonly duration_ms: number | null;
  readonly error_code: string | null;
}

export interface AgentRunEndData {
  readonly run_id: number;
  readonly status: string;
}

export interface AgentApprovalRequiredData {
  readonly approval_id: number;
  readonly conversation_id: number;
  readonly run_id: number;
  readonly tool_call_id: string;
  readonly tool_name: string;
  readonly status: string;
  readonly preview: Readonly<Record<string, unknown>>;
  readonly requested_at: string;
}

/**
 * The agent starts writing its own handoff note (a compaction turn). The run
 * id is null when no model turn runs at all and code writes the boundary.
 */
export interface AgentCompactionStartData {
  readonly compaction_run_id: string | null;
  readonly reason: string;
  readonly auto: boolean;
  /** Tool steps the turn may take before only the note is asked for. */
  readonly max_tool_steps?: number | null;
  /** Seconds the turn has before the code-built fallback is used. */
  readonly timeout_s?: number | null;
}

/**
 * Where a compaction turn stands: `working` is a step that may still use
 * tools (or write the note at once), `writing_note` a step offered no tools
 * that must write the note, and `saving` the boundary being written after
 * the note, or after the code-built fallback when `fallback` is true.
 */
export type AgentCompactionPhase = "working" | "writing_note" | "saving";

/** Sent before each step of a compaction turn and once before its boundary. */
export interface AgentCompactionProgressData {
  readonly compaction_run_id: string | null;
  readonly phase: AgentCompactionPhase;
  readonly attempt: number;
  readonly max_attempts: number;
  /** 1-based step within the attempt; null while saving. */
  readonly step: number | null;
  readonly max_tool_steps: number;
  readonly tools_offered: boolean;
  readonly remaining_s: number | null;
  /** Why the previous attempt was unusable, on the first step of a retry. */
  readonly retry_reason: string | null;
  readonly fallback: boolean;
  readonly fallback_reason: string | null;
}

/** The compaction turn ended: its boundary, or a stop without one. */
export interface AgentCompactionEndData {
  readonly compaction_run_id: string | null;
  readonly entry_id: number | null;
  /** `agent_summary`, `fallback`, or `stopped` (nothing was written). */
  readonly status: string;
  readonly fallback_reason: string | null;
}

export interface AgentErrorData {
  readonly code: string;
  readonly detail: string;
  /** The provider's own, redacted error, when a model call failed. */
  readonly provider?: Record<string, unknown> | null;
}

/**
 * How the server recovers from a failed attempt of the current step:
 * `reconnect` re-sends it after a short wait, `compaction` compacts first,
 * `tool_retry` re-sends it once with advice after a tool call was cut off,
 * and `continue` keeps the cut-off answer and continues where it stopped.
 */
export type AgentStepRetryKind =
  | "reconnect"
  | "compaction"
  | "tool_retry"
  | "continue";

/**
 * A failed attempt of the current step is being retried. When `discarded`
 * is true its partial output was dropped server-side and is never stored,
 * so the client clears it too.
 */
export interface AgentStepRetryData {
  /** The failure category of the attempt that failed. */
  readonly reason: string;
  readonly kind: AgentStepRetryKind;
  readonly retry: number;
  readonly max_retries: number;
  readonly delay_s: number;
  readonly discarded: boolean;
  readonly provider: Record<string, unknown> | null;
}

/** How the run recovered from a failed attempt whose error entry was stored. */
export type AgentStepRecovery = "compaction" | "retry" | "continue";

/**
 * The server stored the error entry of a failed attempt it is recovering
 * from, so the live view shows the same card a reload shows.
 */
export interface AgentStepFailedData {
  readonly entry_id: number | null;
  readonly code: string;
  readonly detail: string;
  readonly provider: Record<string, unknown> | null;
  readonly recovery: AgentStepRecovery;
}

/** One normalized event from the server-sent turn stream. */
export type AgentStreamEvent =
  | { readonly type: "run_start"; readonly data: AgentRunStartData }
  | { readonly type: "message_start"; readonly data: AgentMessageStartData }
  | { readonly type: "message_delta"; readonly data: AgentMessageDeltaData }
  | {
      readonly type: "reasoning_delta";
      readonly data: AgentReasoningDeltaData;
    }
  | { readonly type: "message_end"; readonly data: AgentMessageEndData }
  | { readonly type: "tool_call_delta"; readonly data: AgentToolCallDeltaData }
  | { readonly type: "tool_start"; readonly data: AgentToolStartData }
  | { readonly type: "tool_end"; readonly data: AgentToolEndData }
  | { readonly type: "approval_required"; readonly data: AgentApprovalRequiredData }
  | { readonly type: "run_end"; readonly data: AgentRunEndData }
  | { readonly type: "compaction_start"; readonly data: AgentCompactionStartData }
  | {
      readonly type: "compaction_progress";
      readonly data: AgentCompactionProgressData;
    }
  | { readonly type: "compaction_end"; readonly data: AgentCompactionEndData }
  | { readonly type: "step_retry"; readonly data: AgentStepRetryData }
  | { readonly type: "step_failed"; readonly data: AgentStepFailedData }
  | { readonly type: "error"; readonly data: AgentErrorData };

export interface StreamAgentMessageOptions {
  readonly conversationId: number;
  readonly content: string;
  readonly fileIds?: readonly number[];
  readonly pageContext?: AgentPageContextPayload;
  readonly requestId?: string;
  readonly signal?: AbortSignal;
  readonly onEvent: (event: AgentStreamEvent) => void;
}

export interface StreamAgentRetryOptions {
  readonly conversationId: number;
  readonly requestId?: string;
  readonly signal?: AbortSignal;
  readonly onEvent: (event: AgentStreamEvent) => void;
}

export interface StreamAgentCompactionOptions {
  readonly conversationId: number;
  readonly signal?: AbortSignal;
  readonly onEvent: (event: AgentStreamEvent) => void;
}

export interface StreamAgentApprovalOptions {
  readonly approvalId: number;
  readonly decision: "approve" | "reject";
  /** A schedule request's approval only: the Google actions the person ticked. */
  readonly grants?: readonly string[];
  readonly signal?: AbortSignal;
  readonly onEvent: (event: AgentStreamEvent) => void;
}

type UnknownRecord = Record<string, unknown>;

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringValue(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function numberValue(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function numericRecord(value: unknown): Readonly<Record<string, number>> {
  if (!isRecord(value)) {
    return {};
  }
  const result: Record<string, number> = {};
  for (const [key, item] of Object.entries(value)) {
    const parsed = numberValue(item);
    if (parsed !== null) {
      result[key] = parsed;
    }
  }
  return result;
}

function createRequestId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
    const bytes = new Uint8Array(8);
    crypto.getRandomValues(bytes);
    const suffix = Array.from(bytes, (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
    return `req-${Date.now().toString(36)}-${suffix}`;
  }
  return `req-${Date.now().toString(36)}`;
}

function isAbortError(error: unknown): boolean {
  return (
    (typeof DOMException !== "undefined" &&
      error instanceof DOMException &&
      error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

/** Read enough of a failed response to keep FastAPI's stable error shape. */
async function readFailure(response: Response): Promise<ApiError> {
  let payload: unknown = null;
  try {
    const text = await response.text();
    if (text.length > 0) {
      payload = JSON.parse(text) as unknown;
    }
  } catch {
    payload = null;
  }

  const code = (isRecord(payload) ? stringValue(payload.error) : null) ?? "http_error";
  const sessionFailure =
    response.status === 401 &&
    (code === "authentication_required" || code === "unauthorized");
  if (
    typeof window !== "undefined" &&
    (sessionFailure || code === "account_disabled")
  ) {
    window.dispatchEvent(new Event("apsor-archive:unauthorized"));
  }

  const detail =
    (isRecord(payload) ? stringValue(payload.detail) : null) ??
    (isRecord(payload) ? stringValue(payload.error) : null) ??
    (response.statusText ||
      translate(getActiveLocale(), "chat.errors.requestFailed", {
        status: response.status,
      }));
  return new ApiError(response.status, code, detail, payload);
}

/** Normalize one `approval_required` frame. */
function toApprovalRequiredEvent(
  parsed: UnknownRecord,
): AgentStreamEvent | null {
  const approvalId = numberValue(parsed.approval_id);
  const conversationId = numberValue(parsed.conversation_id);
  const runId = numberValue(parsed.run_id);
  const toolCallId = stringValue(parsed.tool_call_id);
  const toolName = stringValue(parsed.tool_name);
  if (
    approvalId === null ||
    conversationId === null ||
    runId === null ||
    toolCallId === null ||
    toolName === null
  ) {
    return null;
  }
  return {
    type: "approval_required",
    data: {
      approval_id: approvalId,
      conversation_id: conversationId,
      run_id: runId,
      tool_call_id: toolCallId,
      tool_name: toolName,
      status: stringValue(parsed.status) ?? "pending",
      preview: isRecord(parsed.preview) ? parsed.preview : {},
      requested_at: stringValue(parsed.requested_at) ?? "",
    },
  };
}

/** Normalize one text or reasoning delta frame into the matching union member. */
function toDeltaEvent(
  frame: SseFrame,
  parsed: UnknownRecord,
): AgentStreamEvent | null {
  const delta = stringValue(parsed.delta);
  if (delta === null) {
    return null;
  }
  const entryId = numberValue(parsed.entry_id);
  if (frame.event === "reasoning_delta") {
    return {
      type: "reasoning_delta",
      data: { entry_id: entryId, delta },
    };
  }
  return {
    type: "message_delta",
    data: { entry_id: entryId, delta },
  };
}

/** Normalize one `tool_start` frame. */
function toToolStartEvent(parsed: UnknownRecord): AgentStreamEvent | null {
  const callId = stringValue(parsed.tool_call_id);
  const name = stringValue(parsed.name);
  if (callId === null || name === null) {
    return null;
  }
  return {
    type: "tool_start",
    data: {
      entry_id: numberValue(parsed.entry_id),
      tool_call_id: callId,
      parent_tool_call_id: stringValue(parsed.parent_tool_call_id),
      name,
      arguments: isRecord(parsed.arguments) ? parsed.arguments : {},
      parallel_index: numberValue(parsed.parallel_index),
    },
  };
}

/** Normalize one streamed fragment of a tool call's arguments. */
function toToolCallDeltaEvent(parsed: UnknownRecord): AgentStreamEvent | null {
  const callIndex = numberValue(parsed.call_index);
  if (
    callIndex === null ||
    !Number.isInteger(callIndex) ||
    callIndex < 0 ||
    typeof parsed.arguments_delta !== "string"
  ) {
    return null;
  }
  return {
    type: "tool_call_delta",
    data: {
      call_index: callIndex,
      name: stringValue(parsed.name),
      arguments_delta: parsed.arguments_delta,
    },
  };
}

const COMPACTION_PHASES: ReadonlySet<string> = new Set<AgentCompactionPhase>([
  "working",
  "writing_note",
  "saving",
]);

/** Parse the start, progress, or end of the agent's own compaction turn. */
function toCompactionEvent(
  event: "compaction_start" | "compaction_progress" | "compaction_end",
  parsed: Readonly<Record<string, unknown>>,
): AgentStreamEvent | null {
  const runKey = stringValue(parsed.compaction_run_id);
  if (event === "compaction_start") {
    return {
      type: "compaction_start",
      data: {
        compaction_run_id: runKey,
        reason: stringValue(parsed.reason) ?? "auto_context_threshold",
        auto: parsed.auto === true,
        max_tool_steps: numberValue(parsed.max_tool_steps),
        timeout_s: numberValue(parsed.timeout_s),
      },
    };
  }
  if (event === "compaction_progress") {
    const phase = stringValue(parsed.phase);
    const attempt = numberValue(parsed.attempt);
    if (phase === null || !COMPACTION_PHASES.has(phase) || attempt === null) {
      return null;
    }
    return {
      type: "compaction_progress",
      data: {
        compaction_run_id: runKey,
        phase: phase as AgentCompactionPhase,
        attempt,
        max_attempts: numberValue(parsed.max_attempts) ?? attempt,
        step: numberValue(parsed.step),
        max_tool_steps: numberValue(parsed.max_tool_steps) ?? 0,
        tools_offered: parsed.tools_offered === true,
        remaining_s: numberValue(parsed.remaining_s),
        retry_reason: stringValue(parsed.retry_reason),
        fallback: parsed.fallback === true,
        fallback_reason: stringValue(parsed.fallback_reason),
      },
    };
  }
  return {
    type: "compaction_end",
    data: {
      compaction_run_id: runKey,
      entry_id: numberValue(parsed.entry_id),
      status: stringValue(parsed.status) ?? "fallback",
      fallback_reason: stringValue(parsed.fallback_reason),
    },
  };
}

/** Parse one raw SSE frame (without its blank-line delimiter) into an event. */
export function parseAgentStreamFrame(raw: string): AgentStreamEvent | null {
  const frame = parseSseFrame(raw);
  return frame === null ? null : toStreamEvent(frame);
}

/** Normalize one SSE frame into the small event union the UI understands. */
function toStreamEvent(frame: SseFrame): AgentStreamEvent | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(frame.data) as unknown;
  } catch {
    return null;
  }
  if (!isRecord(parsed)) {
    return null;
  }

  if (frame.event === "run_start") {
    const runId = numberValue(parsed.run_id);
    const userEntryId = numberValue(parsed.user_entry_id);
    if (runId === null || userEntryId === null) {
      return null;
    }
    return {
      type: "run_start",
      data: {
        run_id: runId,
        user_entry_id: userEntryId,
        page_context_entry_id: numberValue(parsed.page_context_entry_id),
        page_context_attached: parsed.page_context_attached === true,
        resumed: parsed.resumed === true,
        purpose: parsed.purpose === "compaction" ? "compaction" : "message",
      },
    };
  }

  if (frame.event === "message_start") {
    return {
      type: "message_start",
      data: {
        entry_id: numberValue(parsed.entry_id),
        kind: stringValue(parsed.kind) ?? "pi.assistant",
        role: stringValue(parsed.role),
      },
    };
  }

  if (frame.event === "message_delta" || frame.event === "reasoning_delta") {
    return toDeltaEvent(frame, parsed);
  }

  if (frame.event === "message_end") {
    return {
      type: "message_end",
      data: {
        entry_id: numberValue(parsed.entry_id),
        usage: numericRecord(parsed.usage),
        finish_reason: stringValue(parsed.finish_reason) ?? "unknown",
      },
    };
  }

  if (frame.event === "tool_start") {
    return toToolStartEvent(parsed);
  }

  if (frame.event === "tool_call_delta") {
    return toToolCallDeltaEvent(parsed);
  }

  if (frame.event === "tool_end") {
    const callId = stringValue(parsed.tool_call_id);
    const name = stringValue(parsed.name);
    if (callId === null || name === null) {
      return null;
    }
    return {
      type: "tool_end",
      data: {
        entry_id: numberValue(parsed.entry_id),
        tool_call_id: callId,
        parent_tool_call_id: stringValue(parsed.parent_tool_call_id),
        name,
        status: stringValue(parsed.status) ?? "unknown",
        resource: parsed.resource,
        data: isRecord(parsed.data) ? parsed.data : null,
        duration_ms: numberValue(parsed.duration_ms),
        error_code: stringValue(parsed.error_code),
      },
    };
  }

  if (frame.event === "approval_required") {
    return toApprovalRequiredEvent(parsed);
  }

  if (
    frame.event === "compaction_start" ||
    frame.event === "compaction_progress" ||
    frame.event === "compaction_end"
  ) {
    return toCompactionEvent(frame.event, parsed);
  }

  if (frame.event === "run_end") {
    return {
      type: "run_end",
      data: {
        run_id: numberValue(parsed.run_id) ?? 0,
        status: stringValue(parsed.status) ?? "unknown",
      },
    };
  }

  if (
    frame.event === "step_retry" ||
    frame.event === "step_failed" ||
    frame.event === "error"
  ) {
    return toFailureEvent(frame.event, parsed);
  }

  return null;
}

const STEP_RETRY_KINDS: ReadonlySet<string> = new Set<AgentStepRetryKind>([
  "reconnect",
  "compaction",
  "tool_retry",
  "continue",
]);

/**
 * The recovery kind of a `step_retry` frame. Older servers sent no kind:
 * an output-limit failure was compacted, everything else reconnected.
 */
export function stepRetryKind(
  kind: unknown,
  reason: string,
): AgentStepRetryKind {
  if (typeof kind === "string" && STEP_RETRY_KINDS.has(kind)) {
    return kind as AgentStepRetryKind;
  }
  return reason === "output_limit" ? "compaction" : "reconnect";
}

function stepRecovery(value: unknown): AgentStepRecovery {
  return value === "compaction" || value === "continue" ? value : "retry";
}

/**
 * A retried attempt of a step, a stored failed attempt the run recovers from,
 * or the run's final error, with provider details.
 */
function toFailureEvent(
  event: "step_retry" | "step_failed" | "error",
  parsed: Record<string, unknown>,
): AgentStreamEvent {
  const provider = isRecord(parsed.provider) ? parsed.provider : null;
  if (event === "step_failed") {
    return {
      type: "step_failed",
      data: {
        entry_id: numberValue(parsed.entry_id),
        code: stringValue(parsed.code) ?? "provider_error",
        detail:
          stringValue(parsed.detail) ??
          translate(getActiveLocale(), "chat.errors.runFailed"),
        provider,
        recovery: stepRecovery(parsed.recovery),
      },
    };
  }
  if (event === "step_retry") {
    const reason = stringValue(parsed.reason) ?? "provider_error";
    return {
      type: "step_retry",
      data: {
        reason,
        kind: stepRetryKind(parsed.kind, reason),
        retry: numberValue(parsed.retry) ?? 1,
        max_retries: numberValue(parsed.max_retries) ?? 1,
        delay_s: numberValue(parsed.delay_s) ?? 0,
        discarded: parsed.discarded === true,
        provider,
      },
    };
  }
  return {
    type: "error",
    data: {
      code: stringValue(parsed.code) ?? "agent_error",
      detail:
        stringValue(parsed.detail) ??
        translate(getActiveLocale(), "chat.errors.runFailed"),
      provider,
    },
  };
}

interface AgentStreamRequest {
  readonly path: string;
  readonly body: Readonly<Record<string, unknown>>;
  readonly signal?: AbortSignal;
  readonly onEvent: (event: AgentStreamEvent) => void;
}

async function readTurnStream(
  response: Response,
  onEvent: (event: AgentStreamEvent) => void,
): Promise<void> {
  if (!response.body) {
    throw new ApiError(
      502,
      "stream_unavailable",
      translate(getActiveLocale(), "chat.errors.streamUnavailable"),
      null,
    );
  }

  await readSseStream(response.body, (frame) => {
    const event = toStreamEvent(frame);
    if (event) {
      onEvent(event);
    }
  });
}

/**
 * Open one agent turn and consume its SSE response with the shared parser.
 *
 * The promise resolves when the server closes the stream. Aborting `signal`
 * rejects the fetch, which the server treats as a client disconnect and a
 * cancellation request. Completed entries remain in the transcript.
 */
async function openAgentStream({
  path,
  body,
  signal,
  onEvent,
}: AgentStreamRequest): Promise<void> {
  let response: Response;
  try {
    response = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        Accept: "text/event-stream",
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body),
      signal,
    });
  } catch (error) {
    if (isAbortError(error)) {
      throw error;
    }
    throw new ApiError(
      0,
      "network_error",
      translate(getActiveLocale(), "chat.errors.network"),
      null,
    );
  }

  if (!response.ok) {
    throw await readFailure(response);
  }
  await readTurnStream(response, onEvent);
}

/** Append one user message and stream its agent turn. */
function browserTimePayload(): {
  client_timezone: string;
  client_utc_offset_minutes: number;
} {
  let timezone = "UTC";
  try {
    timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    // Fall back to UTC when the browser withholds the zone.
  }
  return {
    client_timezone: timezone,
    client_utc_offset_minutes: -new Date().getTimezoneOffset(),
  };
}

export async function streamAgentMessage({
  conversationId,
  content,
  fileIds = [],
  pageContext,
  requestId,
  signal,
  onEvent,
}: StreamAgentMessageOptions): Promise<void> {
  await openAgentStream({
    path: `/api/v1/agent/conversations/${conversationId}/messages`,
    body: {
      content,
      file_ids: [...fileIds],
      request_id: requestId ?? createRequestId(),
      ...browserTimePayload(),
      ...(pageContext ? { page_context: pageContext } : {}),
    },
    signal,
    onEvent,
  });
}

/**
 * Retry the latest failed or cancelled run for a conversation.
 *
 * The server reuses the original user entry, so this request deliberately has
 * no `content` or page context. A 409 `agent_run_not_retryable` response means
 * the caller's transcript is stale or the run already completed.
 */
export async function streamAgentRetry({
  conversationId,
  requestId,
  signal,
  onEvent,
}: StreamAgentRetryOptions): Promise<void> {
  await openAgentStream({
    path: `/api/v1/agent/conversations/${conversationId}/retry`,
    body: {
      request_id: requestId ?? createRequestId(),
    },
    signal,
    onEvent,
  });
}

/**
 * Ask the agent to compact its own context now and stream that turn.
 *
 * The stream carries the same events as a message turn, wrapped in
 * `compaction_start` / `compaction_end`, with a `compaction_progress` before
 * each step and before the boundary is written. When no model is usable or nothing is
 * new since the newest boundary, code writes the boundary and the stream holds
 * only those two events, with a null compaction run id and no run events.
 */
export async function streamAgentCompaction({
  conversationId,
  signal,
  onEvent,
}: StreamAgentCompactionOptions): Promise<void> {
  await openAgentStream({
    path: `/api/v1/agent/conversations/${conversationId}/compact`,
    body: {},
    signal,
    onEvent,
  });
}

/**
 * Resolve one durable approval and stream the resumed turn.
 *
 * The backend claims the row before executing, so a duplicate call returns a
 * clear 409 instead of writing a second memory.
 */
export async function streamAgentApproval({
  approvalId,
  decision,
  grants,
  signal,
  onEvent,
}: StreamAgentApprovalOptions): Promise<void> {
  await openAgentStream({
    path: `/api/v1/agent/approvals/${approvalId}/${decision}`,
    body: decision === "approve" && grants !== undefined ? { grants: [...grants] } : {},
    signal,
    onEvent,
  });
}

/** The first frame of an attach stream: where the run stands right now. */
export interface AgentAttachSnapshot {
  /** The run, as `AgentRunSchema` (kept loose; the hook narrows it). */
  readonly run: Readonly<Record<string, unknown>>;
  readonly entries: readonly Readonly<Record<string, unknown>>[];
  readonly pendingApprovals: readonly Readonly<Record<string, unknown>>[];
  /** False when no live events follow and the client must poll. */
  readonly live: boolean;
}

export interface StreamAgentAttachOptions {
  readonly conversationId: number;
  readonly runId: number;
  readonly signal?: AbortSignal;
  readonly onSnapshot: (snapshot: AgentAttachSnapshot) => void;
  readonly onEvent: (event: AgentStreamEvent) => void;
  /** The server has no live bus: poll the stored entries instead. */
  readonly onLiveUnavailable?: () => void;
}

function recordList(value: unknown): readonly UnknownRecord[] {
  return Array.isArray(value) ? value.filter(isRecord) : [];
}

/** Parse the `snapshot` frame of an attach stream; null when malformed. */
export function parseAgentAttachSnapshot(
  data: string,
): AgentAttachSnapshot | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(data) as unknown;
  } catch {
    return null;
  }
  if (!isRecord(parsed) || !isRecord(parsed.run)) {
    return null;
  }
  return {
    run: parsed.run,
    entries: recordList(parsed.entries),
    pendingApprovals: recordList(parsed.pending_approvals),
    live: parsed.live !== false,
  };
}

/**
 * Follow a run the browser did not start (a headless run) without owning it.
 *
 * Aborting `signal` only closes this view: the run keeps going on the server,
 * and stopping it takes the cancel endpoint. The promise resolves when the
 * server ends the stream; a `run_end` event arrives first when the run
 * settled. A reconnect delivers a fresh snapshot, so callers replace their
 * state from it and ignore live events already covered by its entries.
 */
export async function streamAgentAttach({
  conversationId,
  runId,
  signal,
  onSnapshot,
  onEvent,
  onLiveUnavailable,
}: StreamAgentAttachOptions): Promise<void> {
  let response: Response;
  try {
    response = await fetch(
      `/api/v1/agent/conversations/${conversationId}/runs/${runId}/events`,
      {
        method: "GET",
        credentials: "same-origin",
        headers: { Accept: "text/event-stream" },
        signal,
      },
    );
  } catch (error) {
    if (isAbortError(error)) {
      throw error;
    }
    throw new ApiError(
      0,
      "network_error",
      translate(getActiveLocale(), "chat.errors.network"),
      null,
    );
  }
  if (!response.ok) {
    throw await readFailure(response);
  }
  if (!response.body) {
    throw new ApiError(
      502,
      "stream_unavailable",
      translate(getActiveLocale(), "chat.errors.streamUnavailable"),
      null,
    );
  }
  await readSseStream(response.body, (frame) => {
    if (frame.event === "snapshot") {
      const snapshot = parseAgentAttachSnapshot(frame.data);
      if (snapshot !== null) {
        onSnapshot(snapshot);
      }
      return;
    }
    if (frame.event === "live_unavailable") {
      onLiveUnavailable?.();
      return;
    }
    const event = toStreamEvent(frame);
    if (event) {
      onEvent(event);
    }
  });
}
