import { useReadMemory } from "../../generated-apis-types/memories/memories";
import type { MemoryReadSchema } from "../../generated-apis-types/schemas";
import type { MemorySubjectView } from "../../../lib/library-url";
import {
  isMemoryMiss,
  memorySubjectParams,
  otherMemorySubject,
  resolveMemoryRead,
  type ResolvedMemoryRead,
} from "./subject";

interface ResolvedMemoryOptions {
  /** The pool the caller expects; the person's own memories when unknown. */
  readonly subject?: MemorySubjectView | null;
  readonly enabled?: boolean;
  readonly staleTime?: number;
}

/**
 * Read one memory by id from whichever pool holds it. A `[memory:id]`
 * citation or an older chat card does not say whose memory it is, so a miss
 * in the expected pool asks the other one: the agent's own memories and the
 * story memories are read with `subject=agent`. Both reads stay owner-scoped
 * on the server; the answer's pool drives the label and the reader link.
 */
export function useResolvedMemory(
  memoryId: number,
  params: { readonly memory_range: number; readonly trace_history: boolean },
  { subject, enabled = true, staleTime }: ResolvedMemoryOptions = {},
): ResolvedMemoryRead<MemoryReadSchema> & { readonly refetch: () => void } {
  const hint = subject ?? "user";
  const query = (on: boolean) => ({
    query: { enabled: on, retry: false, ...(staleTime === undefined ? {} : { staleTime }) },
  });
  const primary = useReadMemory(
    memoryId,
    { ...params, ...memorySubjectParams(hint) },
    query(enabled),
  );
  const fallback = useReadMemory(
    memoryId,
    { ...params, ...memorySubjectParams(otherMemorySubject(hint)) },
    query(enabled && isMemoryMiss(primary.error)),
  );
  const resolved = resolveMemoryRead(
    hint,
    { data: primary.data, error: primary.error, pending: primary.isLoading },
    { data: fallback.data, error: fallback.error, pending: fallback.isLoading },
  );
  return {
    ...resolved,
    refetch: () => {
      if (resolved.onFallback) {
        void fallback.refetch();
      } else {
        void primary.refetch();
      }
    },
  };
}
