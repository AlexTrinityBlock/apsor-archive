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

/** The other memory pool: the one a miss in `subject` falls back to. */
export function otherMemorySubject(
  subject: MemorySubjectView,
): MemorySubjectView {
  return subject === "agent" ? "user" : "agent";
}

/**
 * Read a stored `subject` hint (`user`, `agent`, or `story`) as the pool that
 * holds the memory. Story memories are read through the agent's pool; any
 * other value (older cards and plain citations carry none) is unknown.
 */
export function memorySubjectHint(value: unknown): MemorySubjectView | null {
  if (value === "agent" || value === "story") {
    return "agent";
  }
  return value === "user" ? "user" : null;
}

/** The pool a read memory belongs to, from the row the API returned. */
export function memoryPoolOf(memory: {
  readonly subject?: string;
  readonly is_story?: boolean;
}): MemorySubjectView {
  if (memory.is_story === true) {
    return "agent";
  }
  return memorySubjectHint(memory.subject) ?? "user";
}

/**
 * A memory id that one pool does not hold answers `404`. A `[memory:id]`
 * citation does not say whose memory it is, so only that miss is worth
 * asking the other pool about; any other failure is shown as it is.
 */
export function isMemoryMiss(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    (error as { readonly status?: unknown }).status === 404
  );
}

/** The parts of one memory query the resolver reads. */
export interface MemoryReadState<T> {
  readonly data: T | undefined;
  readonly error: unknown;
  readonly pending: boolean;
}

/** One memory read across both pools: the hinted pool first, then the other. */
export interface ResolvedMemoryRead<T> {
  readonly data: T | undefined;
  readonly error: unknown;
  readonly loading: boolean;
  /** The pool that answered, or the hinted pool while none has. */
  readonly subject: MemorySubjectView;
  /** Whether a retry should ask the fallback pool rather than the hinted one. */
  readonly onFallback: boolean;
}

/**
 * Combine the hinted pool's read with the fallback pool's read. The fallback
 * is consulted only after the hinted pool answered a miss; when both miss,
 * the first miss is reported so the message names the id that was asked for.
 */
export function resolveMemoryRead<T>(
  hint: MemorySubjectView,
  primary: MemoryReadState<T>,
  fallback: MemoryReadState<T>,
): ResolvedMemoryRead<T> {
  const base = { data: undefined, error: null, loading: false, subject: hint };
  if (primary.data !== undefined) {
    return { ...base, data: primary.data, onFallback: false };
  }
  if (!isMemoryMiss(primary.error)) {
    const failed = primary.error !== null && primary.error !== undefined;
    return failed
      ? { ...base, error: primary.error, onFallback: false }
      : { ...base, loading: primary.pending, onFallback: false };
  }
  if (fallback.data !== undefined) {
    return {
      ...base,
      data: fallback.data,
      subject: otherMemorySubject(hint),
      onFallback: true,
    };
  }
  if (fallback.error !== null && fallback.error !== undefined) {
    const error = isMemoryMiss(fallback.error) ? primary.error : fallback.error;
    return { ...base, error, onFallback: true };
  }
  return { ...base, loading: true, onFallback: true };
}
