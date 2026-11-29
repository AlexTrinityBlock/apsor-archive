import type { ChatStreamSegment } from "./stream-reducer";

/** A blank assistant step with no prose, tools, or reasoning yet. */
export function emptySegment(index: number): ChatStreamSegment {
  return {
    index,
    text: "",
    toolCalls: [],
    reasoning: "",
    reasoningTokens: 0,
    reasoningMs: 0,
    reasoningSince: null,
  };
}

/** Close the segment's open thinking span, adding its length to the total. */
export function closeReasoning(
  segment: ChatStreamSegment,
  now: number,
): ChatStreamSegment {
  if (segment.reasoningSince === null) {
    return segment;
  }
  return {
    ...segment,
    reasoningMs: segment.reasoningMs + Math.max(0, now - segment.reasoningSince),
    reasoningSince: null,
  };
}

/** Milliseconds this segment has spent thinking, including an open span. */
export function reasoningElapsedMs(
  segment: Pick<ChatStreamSegment, "reasoningMs" | "reasoningSince">,
  now: number,
): number {
  const open =
    segment.reasoningSince === null ? 0 : Math.max(0, now - segment.reasoningSince);
  return segment.reasoningMs + open;
}

/**
 * Append one streamed reasoning piece to the newest assistant segment and
 * open its thinking span when it is not already open.
 */
export function appendReasoningDelta(
  segments: readonly ChatStreamSegment[],
  delta: string,
  now: number = Date.now(),
): ChatStreamSegment[] {
  const base = segments.length > 0 ? [...segments] : [emptySegment(1)];
  const lastIndex = base.length - 1;
  const last = base[lastIndex];
  base[lastIndex] = {
    ...last,
    reasoning: last.reasoning + delta,
    reasoningSince:
      last.reasoningSince === null && delta.length > 0 ? now : last.reasoningSince,
  };
  return base;
}
