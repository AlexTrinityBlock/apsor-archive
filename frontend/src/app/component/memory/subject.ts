import type { MemorySubjectView } from "../../../lib/library-url";

/**
 * The `subject` query for a memory API call. The person's own memories are
 * the API default, so `user` sends no parameter and keeps every existing
 * query key unchanged; `agent` reads or writes the agent's memory pool.
 */
export function memorySubjectParams(
  subject: MemorySubjectView,
): { readonly subject: "agent" } | undefined {
  return subject === "agent" ? { subject: "agent" } : undefined;
}

function subjectField(value: unknown): unknown {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Readonly<Record<string, unknown>>).subject
    : undefined;
}

/**
 * Whose memory a `save_memory` call wrote: the result's `subject` when it has
 * one, else the call's arguments. Older transcripts carry neither and were
 * always the person's own memories.
 */
export function toolMemorySubject(
  args: unknown,
  data: unknown,
): MemorySubjectView {
  const subject = subjectField(data) ?? subjectField(args);
  return subject === "agent" ? "agent" : "user";
}
