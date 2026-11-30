import type { MemorySchema, SummarySchema } from "../../../generated-apis-types/schemas";
import type { MemorySaveReceipt } from "../../../component/memory/write-memory";

interface UnknownRecord {
  readonly [key: string]: unknown;
}

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null;
}

function isMemorySchema(value: unknown): value is MemorySchema {
  return (
    isRecord(value) &&
    typeof value.memory_id === "number" &&
    typeof value.content === "string" &&
    (value.status === "active" || value.status === "deprecated") &&
    typeof value.update_time === "string" &&
    Array.isArray(value.supersedes_ids) &&
    value.supersedes_ids.every((id) => typeof id === "number") &&
    (value.superseded_by_id === null || typeof value.superseded_by_id === "number") &&
    typeof value.source === "string" &&
    typeof value.created_at === "string" &&
    (value.deleted_at === null || typeof value.deleted_at === "string")
  );
}

function isSummarySchema(value: unknown): value is SummarySchema {
  return (
    isRecord(value) &&
    typeof value.memory_summary_id === "number" &&
    typeof value.content === "string" &&
    typeof value.period_start === "string" &&
    typeof value.period_end === "string" &&
    typeof value.memory_count === "number" &&
    Array.isArray(value.source_memory_ids) &&
    value.source_memory_ids.every((id) => typeof id === "number") &&
    Array.isArray(value.themes) &&
    value.themes.every((theme) => typeof theme === "string") &&
    (value.generator === "deepseek" || value.generator === "extractive") &&
    (value.model === null || typeof value.model === "string") &&
    typeof value.created_at === "string"
  );
}

/** Recovers the save receipt handed over by the Write memory dialog. */
export function parseMemorySaveReceipt(state: unknown): MemorySaveReceipt | null {
  if (!isRecord(state) || !Array.isArray(state.deprecated)) {
    return null;
  }
  return {
    deprecated: state.deprecated.filter(isMemorySchema),
    summary: isSummarySchema(state.summary) ? state.summary : null,
  };
}

export function parseMemoryId(raw: string | undefined): number | null {
  if (!raw || !/^\d+$/.test(raw)) {
    return null;
  }
  const value = Number(raw);
  return Number.isSafeInteger(value) && value > 0 ? value : null;
}
