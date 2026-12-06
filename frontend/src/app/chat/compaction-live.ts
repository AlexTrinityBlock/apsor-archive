/**
 * Pure rules for a compaction turn as it streams: which live step holds the
 * handoff note, what the agent is doing right now, and the short status the
 * compaction card shows. React-free so it can be tested with bun:test.
 */
import type { TranslationKey } from "../i18n";
import type {
  ChatStreamCompaction,
  ChatStreamSegment,
} from "./hook/stream-reducer";

/** What the agent is doing in its compaction turn right now. */
export type CompactionActivity =
  | { readonly kind: "reading" }
  | { readonly kind: "thinking" }
  | { readonly kind: "tool"; readonly tool: string }
  | { readonly kind: "writing" }
  | { readonly kind: "saving"; readonly fallback: boolean };

/** The live steps of one compaction turn, split the way the card shows them. */
export interface CompactionSegments {
  /** Earlier steps: tool steps and any prose between them, in order. */
  readonly steps: readonly ChatStreamSegment[];
  /**
   * The newest step while it has no tool call: it is thinking or writing,
   * and its text is the handoff note as it streams.
   */
  readonly current: ChatStreamSegment | null;
}

/** Split a compaction turn's live steps into earlier steps and the current one. */
export function splitCompactionSegments(
  segments: readonly ChatStreamSegment[],
): CompactionSegments {
  const last = segments.at(-1);
  const current =
    last !== undefined && last.toolCalls.length === 0 ? last : null;
  const steps = segments.filter(
    (segment) =>
      segment !== current &&
      (segment.toolCalls.length > 0 || segment.text.trim().length > 0),
  );
  return { steps, current };
}

/** The handoff note as it streams: the current step's text, if any. */
export function liveNoteText(split: CompactionSegments): string | null {
  const text = split.current?.text ?? "";
  return text.trim().length > 0 ? text : null;
}

/** What the agent is doing now, from the newest progress and live step. */
export function compactionActivity(
  compaction: ChatStreamCompaction,
  segments: readonly ChatStreamSegment[],
): CompactionActivity {
  const progress = compaction.progress ?? null;
  if (progress?.phase === "saving") {
    return { kind: "saving", fallback: progress.fallback };
  }
  const last = segments.at(-1);
  const runningTool = last?.toolCalls.find((tool) => tool.status === "running");
  if (runningTool !== undefined) {
    return { kind: "tool", tool: runningTool.name };
  }
  if (last !== undefined && last.toolCalls.length === 0) {
    if (last.text.trim().length > 0) {
      return { kind: "writing" };
    }
    if (last.reasoningSince !== null) {
      return { kind: "thinking" };
    }
  }
  return { kind: "reading" };
}

const TOOL_ACTION_KEYS: Readonly<Record<string, TranslationKey>> = {
  save_memory: "chat.compaction.activityMemory",
  text_edit: "chat.compaction.activityNote",
  history_message: "chat.compaction.activitySearch",
  search_knowledge: "chat.compaction.activitySearch",
};

/** The sentence-case label of an activity, as a translation key. */
export function compactionActivityKey(
  activity: CompactionActivity,
): TranslationKey {
  switch (activity.kind) {
    case "tool":
      return TOOL_ACTION_KEYS[activity.tool] ?? "chat.compaction.activityTool";
    case "thinking":
      return "chat.compaction.activityThinking";
    case "writing":
      return "chat.compaction.activityWriting";
    case "saving":
      return activity.fallback
        ? "chat.compaction.activityFallback"
        : "chat.compaction.activitySaving";
    default:
      return "chat.compaction.activityReading";
  }
}

/**
 * Where the turn stands in its bounded budget: "Step 2 of 4" while tools are
 * still offered, nothing on the note-only step or while saving. Without
 * server progress (an older server) the live step number alone is used.
 */
export function compactionStepPosition(
  compaction: ChatStreamCompaction,
  segments: readonly ChatStreamSegment[],
): { readonly step: number; readonly max: number | null } | null {
  const progress = compaction.progress ?? null;
  if (progress === null) {
    return segments.length > 0 ? { step: segments.length, max: null } : null;
  }
  if (!progress.toolsOffered || progress.step === null) {
    return null;
  }
  return { step: progress.step, max: progress.maxToolSteps || null };
}

/** The attempt, only when the first one was unusable and it is asked again. */
export function compactionRetry(
  compaction: ChatStreamCompaction,
): { readonly attempt: number; readonly max: number } | null {
  const progress = compaction.progress ?? null;
  return progress !== null && progress.attempt > 1
    ? { attempt: progress.attempt, max: progress.maxAttempts }
    : null;
}
