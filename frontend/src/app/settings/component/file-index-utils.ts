import type {
  FileIndexLimitsSchema,
  FileIndexPresetSchema,
  FileIndexRebuildJobSchema,
  FileIndexSettingsValuesSchema,
} from "../../generated-apis-types/schemas";

export type FileIndexPresetId = FileIndexSettingsValuesSchema["preset"];
export type FileIndexUnit = FileIndexSettingsValuesSchema["chunk_unit"];

/** Editable advanced fields as typed by the user. */
export interface FileIndexDraft {
  readonly preset: FileIndexPresetId;
  readonly chunk_unit: FileIndexUnit;
  readonly chunk_size: string;
  readonly chunk_overlap: string;
  readonly file_search_top_k: string;
  readonly memory_search_top_k: string;
  readonly summary_search_top_k: string;
}

export type FileIndexField =
  | "chunk_size"
  | "chunk_overlap"
  | "file_search_top_k"
  | "memory_search_top_k"
  | "summary_search_top_k";

/** Memories and summaries a search keeps when the server sends no value. */
export const DEFAULT_KIND_TOP_K = 30;

export interface FileIndexRange {
  readonly min: number;
  readonly max: number;
}

export function draftFromValues(values: FileIndexSettingsValuesSchema): FileIndexDraft {
  return {
    preset: values.preset,
    chunk_unit: values.chunk_unit,
    chunk_size: String(values.chunk_size),
    chunk_overlap: String(values.chunk_overlap),
    file_search_top_k: String(values.file_search_top_k),
    memory_search_top_k: String(values.memory_search_top_k ?? DEFAULT_KIND_TOP_K),
    summary_search_top_k: String(values.summary_search_top_k ?? DEFAULT_KIND_TOP_K),
  };
}

/**
 * Apply a named preset's values to the draft. The memory and summary limits
 * belong to no preset, so the draft keeps its own.
 */
export function draftFromPreset(
  preset: FileIndexPresetSchema,
  current: FileIndexDraft,
): FileIndexDraft {
  return {
    preset: preset.id,
    chunk_unit: preset.chunk_unit,
    chunk_size: String(preset.chunk_size),
    chunk_overlap: String(preset.chunk_overlap),
    file_search_top_k: String(preset.file_search_top_k),
    memory_search_top_k: current.memory_search_top_k,
    summary_search_top_k: current.summary_search_top_k,
  };
}

/** The preset whose values match the draft exactly, else `custom`. */
export function matchingPreset(
  draft: FileIndexDraft,
  presets: readonly FileIndexPresetSchema[],
): FileIndexPresetId {
  const match = presets.find(
    (preset) =>
      preset.chunk_unit === draft.chunk_unit &&
      String(preset.chunk_size) === draft.chunk_size.trim() &&
      String(preset.chunk_overlap) === draft.chunk_overlap.trim() &&
      String(preset.file_search_top_k) === draft.file_search_top_k.trim(),
  );
  return match ? match.id : "custom";
}

/** The allowed range of each field; overlap depends on the current size. */
export function fieldRanges(
  draft: FileIndexDraft,
  limits: FileIndexLimitsSchema,
): Record<FileIndexField, FileIndexRange> {
  const size =
    draft.chunk_unit === "tokens"
      ? { min: limits.token_size_min, max: limits.token_size_max }
      : { min: limits.char_size_min, max: limits.char_size_max };
  const parsedSize = Number(draft.chunk_size.trim());
  const sizeForOverlap =
    Number.isInteger(parsedSize) && parsedSize >= size.min && parsedSize <= size.max
      ? parsedSize
      : size.min;
  return {
    chunk_size: size,
    chunk_overlap: { min: 0, max: Math.floor(sizeForOverlap / 2) },
    file_search_top_k: { min: limits.top_k_min, max: limits.top_k_max },
    memory_search_top_k: { min: limits.top_k_min, max: limits.top_k_max },
    summary_search_top_k: { min: limits.top_k_min, max: limits.top_k_max },
  };
}

/** Field errors as ranges; an empty object means the draft can be saved. */
export function invalidFields(
  draft: FileIndexDraft,
  limits: FileIndexLimitsSchema,
): Partial<Record<FileIndexField, FileIndexRange>> {
  const ranges = fieldRanges(draft, limits);
  const errors: Partial<Record<FileIndexField, FileIndexRange>> = {};
  for (const field of Object.keys(ranges) as FileIndexField[]) {
    const raw = draft[field].trim();
    const value = Number(raw);
    const range = ranges[field];
    if (raw === "" || !Number.isInteger(value) || value < range.min || value > range.max) {
      errors[field] = range;
    }
  }
  return errors;
}

export function valuesFromDraft(draft: FileIndexDraft): FileIndexSettingsValuesSchema {
  return {
    preset: draft.preset,
    chunk_unit: draft.chunk_unit,
    chunk_size: Number(draft.chunk_size.trim()),
    chunk_overlap: Number(draft.chunk_overlap.trim()),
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
  return (
    draft.preset === current.preset &&
    draft.chunk_unit === current.chunk_unit &&
    draft.chunk_size.trim() === current.chunk_size &&
    draft.chunk_overlap.trim() === current.chunk_overlap &&
    draft.file_search_top_k.trim() === current.file_search_top_k &&
    draft.memory_search_top_k.trim() === current.memory_search_top_k &&
    draft.summary_search_top_k.trim() === current.summary_search_top_k
  );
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
