/**
 * The reading order of one persisted agent turn.
 *
 * The transcript stores every provider step as its own assistant entry and
 * every tool call as its own tool-result entry. This module groups one
 * assistant step with the tool results that immediately follow it, so the
 * renderer can keep "prose, tool, prose, tool" in exactly the recorded order.
 *
 * The agent's own compaction turn (the system's request, the agent's steps,
 * its handoff note, and the boundary) becomes one item, grouped by the
 * `data.compaction_run_id` every entry of that turn carries, so an entry in
 * the middle cannot split it.
 *
 * Nothing here changes an entry or reads hidden reasoning; it only describes
 * which entries belong together.
 */
import type { AgentEntrySchema } from "../generated-apis-types/schemas";
import { isProgramLookup } from "./run-code-step";
import {
  assistantText,
  compactionRunId,
  isCarriedCopy,
  isRecord,
  readAssistantMeta,
  readToolCalls,
  readToolResultInfo,
  readToolResultParentId,
  type ToolCallMeta,
  type ToolResultInfo,
} from "./types";

export { compactionRunId } from "./types";

export interface TimelineToolResult {
  readonly entry: AgentEntrySchema;
  readonly info: ToolResultInfo;
  /** The matching call in the assistant step, or null for an orphan result. */
  readonly call: ToolCallMeta | null;
  /** A `run_code` result's program steps, in the order they ran. */
  readonly nested?: readonly TimelineToolResult[];
}

export interface TimelineAssistantStep {
  readonly kind: "assistant";
  readonly entry: AgentEntrySchema;
  readonly text: string;
  /** `data.step` when recorded, otherwise the ordinal assistant step. */
  readonly step: number | null;
  readonly calls: readonly ToolCallMeta[];
  /** Every tool result immediately after this step, in transcript order. */
  readonly results: readonly TimelineToolResult[];
}

export interface TimelineEntry {
  readonly kind: "entry";
  readonly entry: AgentEntrySchema;
}

/**
 * Where a compaction turn stands.
 *
 * - `running`: no boundary yet and its run is still going.
 * - `done`: the handoff note became the boundary.
 * - `failed`: a boundary fell back to the previous summary and recent turns.
 * - `stopped`: the person stopped it; nothing changed.
 * - `ended`: its run ended before a boundary was written; nothing changed.
 */
export type CompactionTurnState =
  | "running"
  | "done"
  | "failed"
  | "stopped"
  | "ended";

/** Run status by run id, as the transcript page reports it. */
export type CompactionRunStatuses = Readonly<Record<string, string>>;

/** One compaction turn written by the agent itself, shown as one card. */
export interface TimelineCompaction {
  readonly kind: "compaction";
  readonly runId: string;
  /** The system's request (and its one retry), never shown as a user bubble. */
  readonly requests: readonly AgentEntrySchema[];
  /** The agent's steps before the note: tool calls and any prose. */
  readonly steps: readonly TimelineAssistantStep[];
  /** The reply that became the handoff note, if one was usable. */
  readonly handoff: AgentEntrySchema | null;
  /** The `pi.compaction` boundary, missing when no boundary was written. */
  readonly boundary: AgentEntrySchema | null;
  readonly state: CompactionTurnState;
  /** Why the boundary fell back; null unless the state is `failed`. */
  readonly fallbackReason: string | null;
}

export type TimelineItem =
  | TimelineAssistantStep
  | TimelineEntry
  | TimelineCompaction;

/** The state of a turn without a boundary, from its run's stored status. */
export function unfinishedCompactionState(
  runStatus: string | null | undefined,
): CompactionTurnState {
  if (runStatus === "running" || runStatus === "waiting") {
    return "running";
  }
  if (runStatus === "cancelled") {
    return "stopped";
  }
  return "ended";
}

function isEmptyStep(
  text: string,
  calls: readonly ToolCallMeta[],
  results: readonly TimelineToolResult[],
  hasError: boolean,
): boolean {
  return (
    text.trim().length === 0 &&
    calls.length === 0 &&
    results.length === 0 &&
    !hasError
  );
}

/**
 * Group assistant entries with their immediately following tool results.
 *
 * A boundary (user, compaction, reset, page context, notice, or an unexpected
 * kind) ends the group. Tool results that are not adjacent to an assistant
 * step stay in the timeline as their own entries, so an orphan or a result
 * separated by a boundary is never dropped. A step with no prose, no call, and
 * no result is omitted rather than rendered as an empty bubble.
 *
 * Carried copies of a waiting message or page context (appended after an
 * automatic compaction so the model reads them again) are left out: the
 * original is already in the reading view. `runStatuses` names how the run of
 * a compaction turn without a boundary ended.
 */
/**
 * Whether a compaction turn is still unsettled on the server: one of its
 * entries was written by a run that is still running, and no boundary with
 * its run key exists yet.
 */
export function hasUnsettledCompaction(
  entries: readonly AgentEntrySchema[],
  runStatuses: CompactionRunStatuses,
): boolean {
  const settled = new Set<string>();
  for (const entry of entries) {
    const runId = compactionRunId(entry);
    if (entry.kind === "pi.compaction" && runId !== null) {
      settled.add(runId);
    }
  }
  return entries.some((entry) => {
    const runId = compactionRunId(entry);
    return (
      runId !== null &&
      entry.kind !== "pi.compaction" &&
      !settled.has(runId) &&
      entry.by_run_id !== null &&
      entry.by_run_id !== undefined &&
      runStatuses[String(entry.by_run_id)] === "running"
    );
  });
}

export function buildTimeline(
  allEntries: readonly AgentEntrySchema[],
  runStatuses: CompactionRunStatuses = {},
): TimelineItem[] {
  const entries = allEntries.some(isCarriedCopy)
    ? allEntries.filter((entry) => !isCarriedCopy(entry))
    : allEntries;
  const groups = new Map<string, AgentEntrySchema[]>();
  for (const entry of entries) {
    const runId = compactionRunId(entry);
    if (runId !== null) {
      const group = groups.get(runId);
      if (group) {
        group.push(entry);
      } else {
        groups.set(runId, [entry]);
      }
    }
  }
  if (groups.size === 0) {
    return groupSteps(entries);
  }
  // Each compaction turn takes the place of its first entry; everything else
  // keeps its order and its own grouping.
  const items: TimelineItem[] = [];
  let pending: AgentEntrySchema[] = [];
  const flush = () => {
    if (pending.length > 0) {
      items.push(...groupSteps(pending));
      pending = [];
    }
  };
  const placed = new Set<string>();
  for (const entry of entries) {
    const runId = compactionRunId(entry);
    if (runId === null) {
      pending.push(entry);
      continue;
    }
    if (placed.has(runId)) {
      continue;
    }
    placed.add(runId);
    flush();
    items.push(
      compactionItem(runId, groups.get(runId) ?? [entry], runStatuses),
    );
  }
  flush();
  return items;
}

function compactionState(
  entries: readonly AgentEntrySchema[],
  boundary: AgentEntrySchema | null,
  runStatuses: CompactionRunStatuses,
): { readonly state: CompactionTurnState; readonly reason: string | null } {
  if (boundary !== null) {
    const data = isRecord(boundary.data) ? boundary.data : null;
    if (data === null || data.compaction_status === "fallback") {
      const reason =
        data !== null && typeof data.fallback_reason === "string"
          ? data.fallback_reason
          : null;
      return { state: "failed", reason };
    }
    return { state: "done", reason: null };
  }
  const run = entries.find((entry) => entry.by_run_id !== null)?.by_run_id;
  const status = run === undefined || run === null ? null : runStatuses[String(run)];
  return { state: unfinishedCompactionState(status), reason: null };
}

function compactionItem(
  runId: string,
  entries: readonly AgentEntrySchema[],
  runStatuses: CompactionRunStatuses,
): TimelineCompaction {
  const boundary =
    entries.find((entry) => entry.kind === "pi.compaction") ?? null;
  const handoff =
    entries.find(
      (entry) =>
        entry.kind === "pi.assistant" &&
        isRecord(entry.data) &&
        entry.data.compaction_handoff === true,
    ) ?? null;
  const requests = entries.filter(
    (entry) => entry.kind === "pi.compaction-request",
  );
  const stepEntries = entries.filter(
    (entry) =>
      (entry.kind === "pi.assistant" || entry.kind === "pi.tool-result") &&
      entry !== handoff,
  );
  const steps = groupSteps(stepEntries).filter(
    (item): item is TimelineAssistantStep => item.kind === "assistant",
  );
  const { state, reason } = compactionState(entries, boundary, runStatuses);
  return {
    kind: "compaction",
    runId,
    requests,
    steps,
    handoff,
    boundary,
    state,
    fallbackReason: reason,
  };
}

/**
 * Put each `run_code` program's steps under its result. A program's steps are
 * stored before its own result; while it waits for an approval there is no
 * result yet, so its tool calls stay in the list as ordinary steps and its
 * tool lookups (`search_tools`, `get_tools`) wait unseen for the result.
 */
export function nestProgramSteps(
  results: readonly TimelineToolResult[],
): TimelineToolResult[] {
  const parents = new Set<string>();
  for (const result of results) {
    if (result.info.meta.tool === "run_code" && result.info.callId !== null) {
      parents.add(result.info.callId);
    }
  }
  const nested = new Map<string, TimelineToolResult[]>();
  const top: TimelineToolResult[] = [];
  for (const result of results) {
    const parentId = readToolResultParentId(result.entry);
    if (parentId !== null && parents.has(parentId)) {
      const list = nested.get(parentId) ?? [];
      list.push(result);
      nested.set(parentId, list);
    } else if (parentId === null || !isProgramLookup(result.info.meta.tool)) {
      top.push(result);
    }
  }
  return top.map((result) =>
    result.info.callId !== null && nested.has(result.info.callId)
      ? { ...result, nested: nested.get(result.info.callId) }
      : result,
  );
}

/**
 * The rows a step's results render as: each `run_code` card followed by the
 * real tool calls its program made, at the same level and in run order. The
 * program's tool lookups stay on the card's summary, never as rows.
 */
export function toolResultRows(
  results: readonly TimelineToolResult[],
): TimelineToolResult[] {
  return results.flatMap((result) => [
    result,
    ...(result.nested ?? []).filter((child) => !isProgramLookup(child.info.meta.tool)),
  ]);
}

function groupSteps(entries: readonly AgentEntrySchema[]): TimelineItem[] {
  const items: TimelineItem[] = [];
  let assistantOrdinal = 0;
  let index = 0;

  while (index < entries.length) {
    const entry = entries[index];
    if (entry.kind !== "pi.assistant") {
      items.push({ kind: "entry", entry });
      index += 1;
      continue;
    }

    assistantOrdinal += 1;
    const meta = readAssistantMeta(entry);
    const text = assistantText(entry);
    const calls = readToolCalls(entry);
    let results: TimelineToolResult[] = [];
    let next = index + 1;
    while (next < entries.length && entries[next].kind === "pi.tool-result") {
      const info = readToolResultInfo(entries[next]);
      const call =
        calls.find((candidate) => candidate.id === info.callId) ?? null;
      results.push({ entry: entries[next], info, call });
      next += 1;
    }
    results = nestProgramSteps(results);

    if (!isEmptyStep(text, calls, results, meta.error !== null)) {
      items.push({
        kind: "assistant",
        entry,
        text,
        step: meta.step ?? assistantOrdinal,
        calls,
        results,
      });
    }
    index = next;
  }

  return items;
}
