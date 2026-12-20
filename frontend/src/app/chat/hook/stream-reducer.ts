/**
 * Pure reducer for one live agent turn. The hook owns transport and React
 * state; everything here is deterministic so it can be tested with bun:test.
 */
import type {
  AgentCompactionPhase,
  AgentStepRecovery,
  AgentStepRetryKind,
  AgentStreamEvent,
} from "../../../apis/agent-stream";
import {
  appendReasoningDelta,
  closeReasoning,
  emptySegment,
} from "./reasoning-stream";
import { AWAITING_APPROVAL, programCallId } from "../run-code-step";
import {
  readResource,
  type ChatFileView,
  type JsonRecord,
  type ResourceMeta,
} from "../types";

export interface ChatStreamTool {
  readonly id: string;
  readonly name: string;
  readonly arguments: JsonRecord | null;
  readonly status: string;
  readonly resource: ResourceMeta | null;
  readonly entryId: number | null;
  readonly data: JsonRecord | null;
  readonly durationMs: number | null;
  readonly errorCode: string | null;
  /** The `run_code` call whose program made this call; its card nests it. */
  readonly parentId?: string | null;
}

/**
 * A tool call the model is still writing: its raw argument text so far, from
 * `tool_call_delta` fragments. Display only; it gives way to the step's real
 * tool card when that call's `tool_start` arrives.
 */
export interface ChatStreamToolDraft {
  /** The call's 0-based position in its step. */
  readonly callIndex: number;
  readonly name: string | null;
  /** The raw JSON text of the arguments received so far. */
  readonly argumentsText: string;
}

/** One assistant step and the tool calls made after its prose. */
export interface ChatStreamSegment {
  /** 1-based step number within this turn. */
  readonly index: number;
  readonly text: string;
  readonly toolCalls: readonly ChatStreamTool[];
  /** Provider reasoning streamed before this step's visible text. */
  readonly reasoning: string;
  /** Provider-reported reasoning tokens for this step, when available. */
  readonly reasoningTokens: number;
  /** Milliseconds of closed reasoning spans in this step. */
  readonly reasoningMs: number;
  /** Epoch ms when the open reasoning span started; null while not thinking. */
  readonly reasoningSince: number | null;
  /**
   * The compaction turn this step belongs to, when the agent was writing its
   * own handoff note; such steps render inside the compaction card.
   */
  readonly compactionRunId?: string | null;
  /**
   * A failed attempt of this step that the server stored and recovered from
   * (`step_failed`); shown in place until the stream ends and the stored
   * entry takes over.
   */
  readonly failure?: ChatStreamFailure | null;
  /**
   * Tool calls still being written, by call index, until their `tool_start`;
   * absent or empty when none is.
   */
  readonly toolDrafts?: readonly ChatStreamToolDraft[];
}

/** A stored failed attempt the run is recovering from. */
export interface ChatStreamFailure {
  readonly entryId: number | null;
  readonly code: string;
  readonly detail: string;
  readonly provider: Record<string, unknown> | null;
  readonly recovery: AgentStepRecovery;
}

/**
 * Where a live compaction turn stands: `failed` fell back to the previous
 * summary, `stopped` was stopped by the person, and `ended` ended before a
 * boundary was written (the run failed or the connection dropped).
 */
export type ChatStreamCompactionStatus =
  | "running"
  | "done"
  | "failed"
  | "stopped"
  | "ended";

/** The latest `compaction_progress` of a live compaction turn. */
export interface ChatStreamCompactionProgress {
  readonly phase: AgentCompactionPhase;
  readonly attempt: number;
  readonly maxAttempts: number;
  /** 1-based step within the attempt; null while the boundary is saved. */
  readonly step: number | null;
  readonly maxToolSteps: number;
  readonly toolsOffered: boolean;
  /** Why the previous attempt was unusable, on the first step of a retry. */
  readonly retryReason: string | null;
  /** The code-built fallback replaces the note (only while saving). */
  readonly fallback: boolean;
  readonly fallbackReason: string | null;
}

/** The agent's own compaction turn as it streams. */
export interface ChatStreamCompaction {
  /** Null when code wrote the boundary without a model turn. */
  readonly runId: string | null;
  readonly auto: boolean;
  readonly status: ChatStreamCompactionStatus;
  readonly fallbackReason: string | null;
  readonly entryId: number | null;
  /** Epoch ms of `compaction_start`, for the elapsed time while it runs. */
  readonly startedAt?: number | null;
  /** Epoch ms of `compaction_end`, for how long it took. */
  readonly endedAt?: number | null;
  /** Where the turn stands; absent until the server reports progress. */
  readonly progress?: ChatStreamCompactionProgress | null;
}

/** A failed attempt of the current step that the server is retrying. */
export interface ChatStreamRetry {
  readonly reason: string;
  /** How the server recovers: reconnect, compact, retry a tool call, continue. */
  readonly kind: AgentStepRetryKind;
  readonly retry: number;
  readonly maxRetries: number;
  readonly provider: Record<string, unknown> | null;
}

/** Why the live view was opened: an answer, or only a compaction turn. */
export type ChatStreamPurpose = "message" | "compaction";

export interface ChatStreamView {
  readonly conversationId: number;
  readonly userContent: string;
  readonly userAttachments: readonly ChatFileView[];
  /** The ordered segment history; earlier prose is never discarded. */
  readonly segments: readonly ChatStreamSegment[];
  /** Aggregate prose kept for the inspector. */
  readonly assistantText: string;
  /** Flat tool list kept for the inspector and memory-title lookup. */
  readonly toolCalls: readonly ChatStreamTool[];
  readonly usage: Readonly<Record<string, number>>;
  readonly finishReason: string | null;
  readonly error: {
    readonly code: string;
    readonly detail: string;
    readonly provider?: Record<string, unknown> | null;
  } | null;
  /** Set while the server retries a failed attempt; cleared by new output. */
  readonly retrying?: ChatStreamRetry | null;
  readonly runId: number | null;
  readonly pageContextEntryId: number | null;
  readonly pageContextAttached: boolean;
  readonly pageContextKey: string | null;
  readonly status: "running" | "waiting" | "done" | "failed";
  /** Compaction turns of this run, in stream order. */
  readonly compactions?: readonly ChatStreamCompaction[];
  /** `compaction` for a manual compaction stream; defaults to `message`. */
  readonly purpose?: ChatStreamPurpose;
}

/** Settle every compaction still running when the run ended without one. */
function settleCompactions(
  state: ChatStreamView,
  status: "stopped" | "ended",
  now: number,
): readonly ChatStreamCompaction[] | undefined {
  if (!state.compactions?.some((item) => item.status === "running")) {
    return state.compactions;
  }
  return state.compactions.map((item) =>
    item.status === "running" ? { ...item, status, endedAt: now } : item,
  );
}

function compactionEndStatus(status: string): ChatStreamCompactionStatus {
  if (status === "agent_summary") {
    return "done";
  }
  if (status === "stopped") {
    return "stopped";
  }
  // The run hit an unexpected error before a boundary was written.
  if (status === "ended") {
    return "ended";
  }
  return "failed";
}

function clearRetry(state: ChatStreamView): ChatStreamView {
  return state.retrying ? { ...state, retrying: null } : state;
}

/** The compaction turn still streaming, if any. */
export function runningCompaction(
  state: ChatStreamView,
): ChatStreamCompaction | null {
  const last = state.compactions?.at(-1);
  return last !== undefined && last.status === "running" ? last : null;
}

function upsertTool(
  tools: readonly ChatStreamTool[],
  callId: string,
  patch: Partial<ChatStreamTool> & { readonly name: string },
): ChatStreamTool[] {
  const index = tools.findIndex((tool) => tool.id === callId);
  if (index < 0) {
    return [
      ...tools,
      {
        id: callId,
        name: patch.name,
        arguments: patch.arguments ?? null,
        status: patch.status ?? "running",
        resource: patch.resource ?? null,
        entryId: patch.entryId ?? null,
        data: patch.data ?? null,
        durationMs: patch.durationMs ?? null,
        errorCode: patch.errorCode ?? null,
        parentId: patch.parentId ?? null,
      },
    ];
  }
  return tools.map((tool, toolIndex) =>
    toolIndex === index ? { ...tool, ...patch, id: callId } : tool,
  );
}

function segmentsText(segments: readonly ChatStreamSegment[]): string {
  // The handoff note is the agent writing to itself, not the answer.
  return segments
    .filter((segment) => !segment.compactionRunId)
    .map((segment) => segment.text)
    .filter((text) => text.length > 0)
    .join("\n\n");
}

/** Keep the aggregate fields and the ordered segments in one assignment. */
function withSegments(
  state: ChatStreamView,
  segments: readonly ChatStreamSegment[],
): ChatStreamView {
  return { ...state, segments, assistantText: segmentsText(segments) };
}

function ensureSegments(
  segments: readonly ChatStreamSegment[],
): ChatStreamSegment[] {
  return segments.length > 0
    ? [...segments]
    : [emptySegment(1)];
}

function updateLastSegment(
  segments: readonly ChatStreamSegment[],
  update: (segment: ChatStreamSegment) => ChatStreamSegment,
): ChatStreamSegment[] {
  const base = ensureSegments(segments);
  const lastIndex = base.length - 1;
  return base.map((segment, index) =>
    index === lastIndex ? update(segment) : segment,
  );
}

function updateSegmentTool(
  segments: readonly ChatStreamSegment[],
  callId: string,
  patch: Partial<ChatStreamTool> & { readonly name: string },
): ChatStreamSegment[] {
  const base = ensureSegments(segments);
  let target = base.findIndex((segment) =>
    segment.toolCalls.some((tool) => tool.id === callId),
  );
  if (target < 0 && patch.parentId) {
    // A program's call lives in the step of its run_code call.
    const parentId = patch.parentId;
    target = base.findIndex((segment) =>
      segment.toolCalls.some((tool) => tool.id === parentId),
    );
  }
  if (target < 0) {
    target = base.length - 1;
  }
  return base.map((segment, index) =>
    index === target
      ? {
          ...segment,
          toolCalls: upsertTool(segment.toolCalls, callId, patch),
        }
      : segment,
  );
}

const NO_DRAFTS: readonly ChatStreamToolDraft[] = [];

/** Append one argument fragment to its call's draft, in call-index order. */
function appendToolDraft(
  drafts: readonly ChatStreamToolDraft[],
  callIndex: number,
  name: string | null,
  delta: string,
): ChatStreamToolDraft[] {
  const existing = drafts.find((draft) => draft.callIndex === callIndex);
  if (existing === undefined) {
    return [...drafts, { callIndex, name, argumentsText: delta }].sort(
      (left, right) => left.callIndex - right.callIndex,
    );
  }
  return drafts.map((draft) =>
    draft === existing
      ? {
          ...draft,
          name: draft.name ?? name,
          argumentsText: draft.argumentsText + delta,
        }
      : draft,
  );
}

/** A segment without any tool-call drafts (the same object when it has none). */
function withoutDrafts(segment: ChatStreamSegment): ChatStreamSegment {
  return (segment.toolDrafts?.length ?? 0) > 0
    ? { ...segment, toolDrafts: NO_DRAFTS }
    : segment;
}

/** Drop every draft: no real tool event will follow them any more. */
function dropAllDrafts(state: ChatStreamView): ChatStreamView {
  if (!state.segments.some((segment) => (segment.toolDrafts?.length ?? 0) > 0)) {
    return state;
  }
  return withSegments(state, state.segments.map(withoutDrafts));
}

/**
 * The real `tool_start` of a model call replaces its draft: the draft at the
 * call's position when the server sends one, else the earliest draft (a
 * step's calls start in order).
 */
function settleDraft(
  segments: readonly ChatStreamSegment[],
  callId: string,
  position: number | null,
): readonly ChatStreamSegment[] {
  const target = segments.findIndex((segment) =>
    segment.toolCalls.some((tool) => tool.id === callId),
  );
  const segment = segments[target];
  const drafts = segment?.toolDrafts ?? NO_DRAFTS;
  if (drafts.length === 0) {
    return segments;
  }
  const match =
    position === null
      ? drafts[0]
      : drafts.find((draft) => draft.callIndex === position);
  if (match === undefined) {
    return segments;
  }
  const next = segments.slice();
  next[target] = {
    ...segment,
    toolDrafts: drafts.filter((draft) => draft !== match),
  };
  return next;
}

/** Close every open reasoning span: thinking has ended for this step. */
function endThinking(state: ChatStreamView, now: number): ChatStreamView {
  if (!state.segments.some((segment) => segment.reasoningSince !== null)) {
    return state;
  }
  return withSegments(
    state,
    state.segments.map((segment) => closeReasoning(segment, now)),
  );
}

function startAssistantSegment(
  state: ChatStreamView,
  now: number,
): ChatStreamView {
  // A draft whose tool events never came (a cut-off step) is stale now.
  const segments = endThinking(state, now).segments.map(withoutDrafts);
  const current = segments.at(-1);
  const fresh =
    current === undefined ||
    current.text.length > 0 ||
    current.toolCalls.length > 0 ||
    current.reasoning.length > 0 ||
    // A failed attempt's card stays with its own step.
    (current.failure ?? null) !== null;
  const compactionRunId = runningCompaction(state)?.runId ?? null;
  if (fresh) {
    segments.push({ ...emptySegment(segments.length + 1), compactionRunId });
  } else if (current !== undefined && current.compactionRunId !== compactionRunId) {
    segments[segments.length - 1] = { ...current, compactionRunId };
  }
  // The header's finish status and usage describe the answer, so a
  // compaction step leaves them as they were.
  const resetAnswer = fresh && compactionRunId === null;
  return {
    ...withSegments(state, segments),
    finishReason: resetAnswer ? null : state.finishReason,
    usage: resetAnswer ? {} : state.usage,
    status: "running",
  };
}

/** Apply one server event at the current wall-clock time. */
export function applyStreamEvent(
  state: ChatStreamView,
  event: AgentStreamEvent,
): ChatStreamView {
  return applyStreamEventAt(state, event, Date.now());
}

/**
 * Apply one server event. `now` (epoch ms) times the thinking spans: a span
 * opens at the first reasoning delta of a step and closes at the step's first
 * answer text, a tool call, the end of the message, or the end of the run.
 */
export function applyStreamEventAt(
  state: ChatStreamView,
  event: AgentStreamEvent,
  now: number,
): ChatStreamView {
  switch (event.type) {
    case "run_start":
      return {
        ...state,
        runId: event.data.run_id,
        pageContextEntryId: event.data.page_context_entry_id,
        pageContextAttached: event.data.page_context_attached,
        purpose:
          event.data.purpose === "compaction"
            ? "compaction"
            : (state.purpose ?? "message"),
      };
    case "message_start":
      return startAssistantSegment(clearRetry(state), now);
    case "message_delta": {
      const segments = updateLastSegment(state.segments, (segment) => {
        const closed =
          event.data.delta.length > 0 ? closeReasoning(segment, now) : segment;
        return { ...closed, text: closed.text + event.data.delta };
      });
      return withSegments(clearRetry(state), segments);
    }
    case "reasoning_delta":
      return withSegments(
        clearRetry(state),
        appendReasoningDelta(state.segments, event.data.delta, now),
      );
    case "tool_call_delta": {
      // The model has moved from thinking to writing a call.
      const ended = endThinking(clearRetry(state), now);
      const { call_index, name, arguments_delta } = event.data;
      return withSegments(
        ended,
        updateLastSegment(ended.segments, (segment) => ({
          ...segment,
          toolDrafts: appendToolDraft(
            segment.toolDrafts ?? NO_DRAFTS,
            call_index,
            name,
            arguments_delta,
          ),
        })),
      );
    }
    case "step_retry": {
      // A discarded attempt's partial output was never stored: drop it from
      // the step so the retried attempt does not repeat it on screen. A
      // cut-off answer that is continued (`discarded` false) keeps its text.
      const segments = event.data.discarded
        ? updateLastSegment(state.segments, (segment) => ({
            ...segment,
            text: "",
            reasoning: "",
            reasoningTokens: 0,
            reasoningMs: 0,
            reasoningSince: null,
            toolDrafts: NO_DRAFTS,
          }))
        : state.segments;
      return {
        ...withSegments(state, segments),
        retrying: {
          reason: event.data.reason,
          kind: event.data.kind,
          retry: event.data.retry,
          maxRetries: event.data.max_retries,
          provider: event.data.provider,
        },
      };
    }
    case "step_failed": {
      const failure: ChatStreamFailure = {
        entryId: event.data.entry_id,
        code: event.data.code,
        detail: event.data.detail,
        provider: event.data.provider,
        recovery: event.data.recovery,
      };
      const ended = endThinking(state, now);
      return withSegments(
        ended,
        updateLastSegment(ended.segments, (segment) => ({
          ...withoutDrafts(segment),
          failure,
        })),
      );
    }
    case "message_end": {
      const ended = endThinking(state, now);
      const reasoningTokens = event.data.usage.reasoning_tokens ?? 0;
      const segments =
        reasoningTokens > 0
          ? updateLastSegment(ended.segments, (segment) => ({
              ...segment,
              reasoningTokens,
            }))
          : ended.segments;
      // A compaction step's usage and finish status are not the answer's.
      if (ended.segments.at(-1)?.compactionRunId) {
        return withSegments(ended, segments);
      }
      return {
        ...withSegments(ended, segments),
        usage: event.data.usage,
        finishReason: event.data.finish_reason,
      };
    }
    case "tool_start": {
      const patch = {
        name: event.data.name,
        arguments: event.data.arguments,
        status: "running",
        entryId: event.data.entry_id,
        parentId: event.data.parent_tool_call_id ?? null,
      } as const;
      const ended = endThinking(state, now);
      const placed = updateSegmentTool(
        ended.segments,
        event.data.tool_call_id,
        patch,
      );
      // A program's own call never had a draft; a model call replaces its own
      // in the same transition, so the card takes the draft's place.
      const segments =
        patch.parentId === null
          ? settleDraft(
              placed,
              event.data.tool_call_id,
              event.data.parallel_index ?? null,
            )
          : placed;
      return {
        ...withSegments(ended, segments),
        toolCalls: upsertTool(ended.toolCalls, event.data.tool_call_id, patch),
      };
    }
    case "tool_end": {
      const patch = {
        name: event.data.name,
        status: event.data.status,
        resource: readResource(event.data.resource),
        entryId: event.data.entry_id,
        data: event.data.data,
        durationMs: event.data.duration_ms,
        errorCode: event.data.error_code,
        parentId: event.data.parent_tool_call_id ?? null,
      };
      return {
        ...withSegments(
          state,
          updateSegmentTool(state.segments, event.data.tool_call_id, patch),
        ),
        toolCalls: upsertTool(state.toolCalls, event.data.tool_call_id, patch),
      };
    }
    case "approval_required": {
      const waiting = { ...endThinking(state, now), status: "waiting" } as const;
      // A program's call that needs approval joins its program's steps, so
      // the run_code card counts it and reads as waiting; its approval card
      // stays the row the person acts on.
      const parentId = programCallId(event.data.tool_call_id);
      if (parentId === null || !state.toolCalls.some((tool) => tool.id === parentId)) {
        return waiting;
      }
      const patch = {
        name: event.data.tool_name,
        status: AWAITING_APPROVAL,
        parentId,
      };
      return {
        ...withSegments(
          waiting,
          updateSegmentTool(waiting.segments, event.data.tool_call_id, patch),
        ),
        toolCalls: upsertTool(waiting.toolCalls, event.data.tool_call_id, patch),
      };
    }
    case "compaction_start":
      return {
        ...endThinking(state, now),
        compactions: [
          ...(state.compactions ?? []),
          {
            runId: event.data.compaction_run_id,
            auto: event.data.auto,
            status: "running",
            fallbackReason: null,
            entryId: null,
            startedAt: now,
            endedAt: null,
            progress: null,
          },
        ],
      };
    case "compaction_progress": {
      const data = event.data;
      const progress: ChatStreamCompactionProgress = {
        phase: data.phase,
        attempt: data.attempt,
        maxAttempts: data.max_attempts,
        step: data.step,
        maxToolSteps: data.max_tool_steps,
        toolsOffered: data.tools_offered,
        retryReason: data.retry_reason,
        fallback: data.fallback,
        fallbackReason: data.fallback_reason,
      };
      return {
        ...clearRetry(state),
        compactions: (state.compactions ?? []).map((item) =>
          item.runId === data.compaction_run_id && item.status === "running"
            ? { ...item, progress }
            : item,
        ),
      };
    }
    case "compaction_end":
      return {
        ...endThinking(state, now),
        compactions: (state.compactions ?? []).map((item) =>
          item.runId === event.data.compaction_run_id
            ? {
                ...item,
                status: compactionEndStatus(event.data.status),
                fallbackReason: event.data.fallback_reason,
                entryId: event.data.entry_id,
                endedAt: now,
              }
            : item,
        ),
      };
    case "run_end": {
      const status = event.data.status;
      let mapped: ChatStreamView["status"] = "failed";
      if (status === "completed" || status === "cancelled") {
        mapped = "done";
      } else if (status === "waiting") {
        mapped = "waiting";
      }
      // A compaction still open when the run ends was stopped only when the
      // run was cancelled; otherwise it ended before it could finish.
      const compactions = settleCompactions(
        state,
        status === "cancelled" ? "stopped" : "ended",
        now,
      );
      return {
        ...dropAllDrafts(endThinking(clearRetry(state), now)),
        status: mapped,
        compactions,
      };
    }
    case "error":
      return {
        ...dropAllDrafts(endThinking(clearRetry(state), now)),
        error: event.data,
        status: "failed",
        compactions: settleCompactions(state, "ended", now),
      };
    default:
      return state;
  }
}

/** Seed state for a turn before the first server event arrives. */
export function createStreamView(
  conversationId: number,
  userContent: string,
  userAttachments: readonly ChatFileView[],
  pageContextKey: string | null,
  purpose: ChatStreamPurpose = "message",
): ChatStreamView {
  return {
    purpose,
    conversationId,
    userContent,
    userAttachments,
    segments: [],
    assistantText: "",
    toolCalls: [],
    usage: {},
    finishReason: null,
    error: null,
    runId: null,
    pageContextEntryId: null,
    pageContextAttached: false,
    pageContextKey,
    status: "running",
  };
}

/** The tool call a pressed approval resumes, known before any server event. */
export interface ResolvedApprovalSeed {
  readonly runId: number;
  readonly callId: string;
  readonly name: string;
  readonly arguments: JsonRecord | null;
  readonly decision: "approve" | "reject";
}

/**
 * Show a resolved approval in the live turn the moment it is pressed.
 *
 * The run id comes from the approval, so approvals still open on the same run
 * keep their place after the live turn. An approved write appears at once as
 * a pending tool step; the server's `tool_end` for the same call id settles it
 * in place, and the resumed steps follow it in stream order. A rejection has
 * nothing to wait for, so only the run id is seeded.
 */
export function seedResolvedApproval(
  view: ChatStreamView,
  seed: ResolvedApprovalSeed,
): ChatStreamView {
  const withRun: ChatStreamView = { ...view, runId: seed.runId };
  if (seed.decision !== "approve") {
    return withRun;
  }
  const patch = {
    name: seed.name,
    arguments: seed.arguments,
    status: "running",
    // A program's call resumes under its run_code card, not as a new row.
    parentId: programCallId(seed.callId),
  } as const;
  return {
    ...withSegments(
      withRun,
      updateSegmentTool(withRun.segments, seed.callId, patch),
    ),
    toolCalls: upsertTool(withRun.toolCalls, seed.callId, patch),
  };
}

/** Token-sized events that may be buffered until the next animation frame. */
export function isDeltaEvent(event: AgentStreamEvent): boolean {
  return (
    event.type === "message_delta" ||
    event.type === "reasoning_delta" ||
    event.type === "tool_call_delta"
  );
}

/**
 * Merge adjacent deltas of the same kind so a frame's worth of tokens costs
 * one state transition. Order across kinds is preserved exactly.
 */
export function coalesceDeltas(
  events: readonly AgentStreamEvent[],
): AgentStreamEvent[] {
  const merged: AgentStreamEvent[] = [];
  for (const event of events) {
    const previous = merged.at(-1);
    if (previous?.type === "message_delta" && event.type === "message_delta") {
      merged[merged.length - 1] = {
        ...previous,
        data: { ...previous.data, delta: previous.data.delta + event.data.delta },
      };
      continue;
    }
    if (
      previous?.type === "reasoning_delta" &&
      event.type === "reasoning_delta"
    ) {
      merged[merged.length - 1] = {
        ...previous,
        data: { ...previous.data, delta: previous.data.delta + event.data.delta },
      };
      continue;
    }
    if (
      previous?.type === "tool_call_delta" &&
      event.type === "tool_call_delta" &&
      previous.data.call_index === event.data.call_index
    ) {
      merged[merged.length - 1] = {
        ...previous,
        data: {
          ...previous.data,
          name: previous.data.name ?? event.data.name,
          arguments_delta:
            previous.data.arguments_delta + event.data.arguments_delta,
        },
      };
      continue;
    }
    merged.push(event);
  }
  return merged;
}

/** Apply a batch of events in order, all stamped with the same `now`. */
export function applyStreamEvents(
  state: ChatStreamView,
  events: readonly AgentStreamEvent[],
  now: number = Date.now(),
): ChatStreamView {
  return coalesceDeltas(events).reduce(
    (current, event) => applyStreamEventAt(current, event, now),
    state,
  );
}

/**
 * Settle a turn whose stream ended without `run_end`: the reader stopped it or
 * the connection dropped. Open thinking spans close, so the live panel stops
 * ticking and collapses while the transcript refetch is still in flight.
 * `done` means the reader stopped it, so an open compaction was stopped;
 * `failed` means the connection dropped, so it ended before it finished.
 */
export function settleInterruptedStream(
  state: ChatStreamView,
  status: "done" | "failed",
  now: number = Date.now(),
): ChatStreamView {
  const ended = dropAllDrafts(endThinking(state, now));
  const compactions = settleCompactions(
    ended,
    status === "done" ? "stopped" : "ended",
    now,
  );
  const settled =
    compactions === ended.compactions ? ended : { ...ended, compactions };
  return settled.status === "running" ? { ...settled, status } : settled;
}
