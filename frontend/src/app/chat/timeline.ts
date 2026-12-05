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
import {
  assistantText,
  isRecord,
  readAssistantMeta,
  readToolCalls,
  readToolResultInfo,
  type ToolCallMeta,
  type ToolResultInfo,
} from "./types";

export interface TimelineToolResult {
  readonly entry: AgentEntrySchema;
  readonly info: ToolResultInfo;
  /** The matching call in the assistant step, or null for an orphan result. */
  readonly call: ToolCallMeta | null;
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
  /** The `pi.compaction` boundary, missing when the turn was stopped. */
  readonly boundary: AgentEntrySchema | null;
  readonly state: "done" | "failed";
  /** Why the boundary fell back, or `stopped` when none was written. */
  readonly fallbackReason: string | null;
}

export type TimelineItem =
  | TimelineAssistantStep
  | TimelineEntry
  | TimelineCompaction;

const COMPACTION_TURN_KINDS = new Set([
  "pi.compaction-request",
  "pi.assistant",
  "pi.tool-result",
  "pi.compaction",
]);

/** The compaction turn an entry belongs to, or null. */
export function compactionRunId(entry: AgentEntrySchema): string | null {
  if (!COMPACTION_TURN_KINDS.has(entry.kind) || !isRecord(entry.data)) {
    return null;
  }
  const value = entry.data.compaction_run_id;
  return typeof value === "string" && value.length > 0 ? value : null;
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
 */
export function buildTimeline(
  entries: readonly AgentEntrySchema[],
): TimelineItem[] {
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
    items.push(compactionItem(runId, groups.get(runId) ?? [entry]));
  }
  flush();
  return items;
}

function compactionItem(
  runId: string,
  entries: readonly AgentEntrySchema[],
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
  const data = boundary && isRecord(boundary.data) ? boundary.data : null;
  const fellBack = data === null || data.compaction_status === "fallback";
  let reason: string | null = "stopped";
  if (data !== null) {
    reason =
      typeof data.fallback_reason === "string" ? data.fallback_reason : null;
  }
  return {
    kind: "compaction",
    runId,
    requests,
    steps,
    handoff,
    boundary,
    state: fellBack ? "failed" : "done",
    fallbackReason: fellBack ? reason : null,
  };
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
    const results: TimelineToolResult[] = [];
    let next = index + 1;
    while (next < entries.length && entries[next].kind === "pi.tool-result") {
      const info = readToolResultInfo(entries[next]);
      const call =
        calls.find((candidate) => candidate.id === info.callId) ?? null;
      results.push({ entry: entries[next], info, call });
      next += 1;
    }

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
