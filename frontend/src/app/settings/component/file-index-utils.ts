import type {
  FileIndexLimitsSchema,
  FileIndexRebuildJobSchema,
  FileIndexSettingsValuesSchema,
} from "../../generated-apis-types/schemas";

/** The search result counts as typed by the user. */
export interface FileIndexDraft {
  readonly file_search_top_k: string;
  readonly memory_search_top_k: string;
  readonly summary_search_top_k: string;
}

export type FileIndexField = keyof FileIndexDraft;

export const FILE_INDEX_FIELDS: readonly FileIndexField[] = [
  "file_search_top_k",
  "memory_search_top_k",
  "summary_search_top_k",
];

/** Results per kind a search keeps when the server sends no value. */
export const DEFAULT_KIND_TOP_K = 16;

export interface FileIndexRange {
  readonly min: number;
  readonly max: number;
}

export function draftFromValues(values: FileIndexSettingsValuesSchema): FileIndexDraft {
  return {
    file_search_top_k: String(values.file_search_top_k ?? DEFAULT_KIND_TOP_K),
    memory_search_top_k: String(values.memory_search_top_k ?? DEFAULT_KIND_TOP_K),
    summary_search_top_k: String(values.summary_search_top_k ?? DEFAULT_KIND_TOP_K),
  };
}

/** Every count shares the same range: at least one, at most the candidate pool. */
export function fieldRange(limits: FileIndexLimitsSchema): FileIndexRange {
  return { min: limits.top_k_min, max: limits.top_k_max };
}

/** Field errors as ranges; an empty object means the draft can be saved. */
export function invalidFields(
  draft: FileIndexDraft,
  limits: FileIndexLimitsSchema,
): Partial<Record<FileIndexField, FileIndexRange>> {
  const range = fieldRange(limits);
  const errors: Partial<Record<FileIndexField, FileIndexRange>> = {};
  for (const field of FILE_INDEX_FIELDS) {
    const raw = draft[field].trim();
    const value = Number(raw);
    if (raw === "" || !Number.isInteger(value) || value < range.min || value > range.max) {
      errors[field] = range;
    }
  }
  return errors;
}

export function valuesFromDraft(draft: FileIndexDraft): FileIndexSettingsValuesSchema {
  return {
    file_search_top_k: Number(draft.file_search_top_k.trim()),
    memory_search_top_k: Number(draft.memory_search_top_k.trim()),
    summary_search_top_k: Number(draft.summary_search_top_k.trim()),
  };
}

export function draftEquals(
  draft: FileIndexDraft,
  values: FileIndexSettingsValuesSchema,
): boolean {
  const current = draftFromValues(values);
  return FILE_INDEX_FIELDS.every((field) => draft[field].trim() === current[field]);
}

const ACTIVE_STATUSES: ReadonlySet<string> = new Set([
  "queued",
  "running",
  "paused",
  "cancelling",
]);

export function isActiveJob(job: FileIndexRebuildJobSchema | null | undefined): boolean {
  return job !== null && job !== undefined && ACTIVE_STATUSES.has(job.status);
}

/** Whether the status should be polled: only while a job is moving. */
export function shouldPoll(job: FileIndexRebuildJobSchema | null | undefined): boolean {
  return job !== null && job !== undefined && ["queued", "running", "cancelling"].includes(job.status);
}

/** Whole-number progress percent, 0–100, counting skipped files as done. */
export function progressPercent(job: FileIndexRebuildJobSchema): number {
  if (job.files_total <= 0) {
    return 0;
  }
  const done = job.files_done + job.files_skipped;
  return Math.max(0, Math.min(100, Math.round((done / job.files_total) * 100)));
}
