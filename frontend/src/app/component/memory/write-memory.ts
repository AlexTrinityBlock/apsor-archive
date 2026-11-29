import type { QueryClient } from "@tanstack/react-query";

import type {
  MemorySaveSchema,
  MemorySchema,
  SummarySchema,
} from "../../generated-apis-types/schemas";
import type { Translate } from "../../i18n";

/** The memory body limit enforced by the API, mirrored for instant feedback. */
export const MEMORY_CONTENT_LIMIT = 8000;

/** The API's supersede ceiling for one save. */
export const MEMORY_SUPERSEDE_LIMIT = 50;

/** The count turns amber from here so the limit never arrives by surprise. */
export const MEMORY_CONTENT_WARNING = 7600;

/**
 * What a save hands the memory reader through navigation state: the memories
 * it deprecated and any auto-created summary, shown as the save receipt.
 */
export interface MemorySaveReceipt {
  readonly deprecated: MemorySchema[];
  readonly summary: SummarySchema | null;
}

/** Builds the reader's navigation-state receipt from a save response. */
export function memorySaveReceipt(result: MemorySaveSchema): MemorySaveReceipt {
  return { deprecated: result.deprecated, summary: result.summary };
}

/** The current local time in the `datetime-local` input format. */
export function nowLocalInput(): string {
  const now = new Date();
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}T${pad(now.getHours())}:${pad(now.getMinutes())}`;
}

export interface ParsedSupersedes {
  readonly ids: number[];
  readonly error: string | null;
}

/** Parses the comma-separated supersede field while preserving first-seen order. */
export function parseSupersedes(raw: string, t: Translate): ParsedSupersedes {
  const trimmed = raw.trim();
  if (trimmed.length === 0) {
    return { ids: [], error: null };
  }
  const seen = new Set<number>();
  for (const token of trimmed.split(/[\s,]+/).filter(Boolean)) {
    if (!/^\d+$/.test(token)) {
      return {
        ids: [],
        error: t("memory.writeDialog.supersedesInvalidFormat"),
      };
    }
    const id = Number(token);
    if (!Number.isSafeInteger(id) || id < 1) {
      return { ids: [], error: t("memory.writeDialog.supersedesPositive") };
    }
    seen.add(id);
  }
  if (seen.size > MEMORY_SUPERSEDE_LIMIT) {
    return { ids: [], error: t("memory.writeDialog.supersedesLimit") };
  }
  return { ids: [...seen], error: null };
}

/** The success toast, naming how many earlier memories the save deprecated. */
export function savedMemoryMessage(
  t: Translate,
  memoryId: number,
  deprecatedCount: number,
): string {
  if (deprecatedCount === 0) {
    return t("memory.writeDialog.savedToast", { id: memoryId });
  }
  if (deprecatedCount === 1) {
    return t("memory.writeDialog.savedToastWithDeprecatedOne", { id: memoryId });
  }
  return t("memory.writeDialog.savedToastWithDeprecatedOther", {
    id: memoryId,
    count: deprecatedCount,
  });
}

/**
 * Invalidates every memory query variant plus the derived archive surfaces
 * after a save. Generated keys use the full path as their first element, so
 * the reader entries of the deprecated memories need a predicate rather than
 * one literal prefix. A save may also create a summary.
 */
export function invalidateAfterMemorySave(queryClient: QueryClient): void {
  void queryClient.invalidateQueries({
    predicate: (query) => {
      const [root] = query.queryKey;
      return typeof root === "string" && root.startsWith("/api/v1/memories");
    },
  });
  for (const key of [
    "/api/v1/stats",
    "/api/v1/timeline",
    "/api/v1/summaries",
    "/api/v1/search",
  ]) {
    void queryClient.invalidateQueries({ queryKey: [key] });
  }
}
