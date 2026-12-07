import type {
  VectorSearchSettingsValuesSchema,
  VectorSearchStatusSchema,
} from "../../generated-apis-types/schemas";

/** Numeric fields of the vector search form, with pgvector 0.8's bounds. */
export const VECTOR_NUMBER_FIELDS = [
  { key: "m", min: 2, max: 100, step: 1 },
  { key: "ef_construction", min: 4, max: 1000, step: 1 },
  { key: "ef_search", min: 1, max: 1000, step: 1 },
  { key: "max_scan_tuples", min: 1, max: 2_147_483_647, step: 1 },
  { key: "scan_mem_multiplier", min: 1, max: 1000, step: 0.5 },
] as const;

export type VectorNumberField = (typeof VECTOR_NUMBER_FIELDS)[number]["key"];

export type VectorSearchDraft = {
  readonly mode: VectorSearchSettingsValuesSchema["mode"];
  readonly iterative_scan: VectorSearchSettingsValuesSchema["iterative_scan"];
} & { readonly [K in VectorNumberField]: string };

export function vectorDraftFromValues(
  values: VectorSearchSettingsValuesSchema,
): VectorSearchDraft {
  return {
    mode: values.mode,
    iterative_scan: values.iterative_scan,
    m: String(values.m),
    ef_construction: String(values.ef_construction),
    ef_search: String(values.ef_search),
    max_scan_tuples: String(values.max_scan_tuples),
    scan_mem_multiplier: String(values.scan_mem_multiplier),
  };
}

function parseField(field: (typeof VECTOR_NUMBER_FIELDS)[number], raw: string): number | null {
  const trimmed = raw.trim();
  if (trimmed === "") {
    return null;
  }
  const value = Number(trimmed);
  if (!Number.isFinite(value) || value < field.min || value > field.max) {
    return null;
  }
  if (field.step === 1 && !Number.isInteger(value)) {
    return null;
  }
  return value;
}

/** The fields whose value is out of range; `ef_construction` must also be at least 2 × m. */
export function invalidVectorFields(draft: VectorSearchDraft): ReadonlySet<VectorNumberField> {
  const invalid = new Set<VectorNumberField>();
  for (const field of VECTOR_NUMBER_FIELDS) {
    if (parseField(field, draft[field.key]) === null) {
      invalid.add(field.key);
    }
  }
  const m = Number(draft.m);
  const efConstruction = Number(draft.ef_construction);
  if (!invalid.has("m") && !invalid.has("ef_construction") && efConstruction < 2 * m) {
    invalid.add("ef_construction");
  }
  return invalid;
}

export function vectorValuesFromDraft(draft: VectorSearchDraft): VectorSearchSettingsValuesSchema {
  return {
    mode: draft.mode,
    iterative_scan: draft.iterative_scan,
    m: Number(draft.m),
    ef_construction: Number(draft.ef_construction),
    ef_search: Number(draft.ef_search),
    max_scan_tuples: Number(draft.max_scan_tuples),
    scan_mem_multiplier: Number(draft.scan_mem_multiplier),
  };
}

export function vectorDraftEquals(
  draft: VectorSearchDraft,
  values: VectorSearchSettingsValuesSchema,
): boolean {
  const current = vectorDraftFromValues(values);
  return (Object.keys(current) as (keyof VectorSearchDraft)[]).every(
    (key) => draft[key].trim() === current[key],
  );
}

/** Percent of vectors already written by the active model (100 when nothing is stale). */
export function reembedPercent(status: VectorSearchStatusSchema): number {
  const total = status.stale_chunks + status.current_model_chunks;
  if (total === 0 || status.stale_chunks === 0) {
    return 100;
  }
  return Math.floor((status.current_model_chunks / total) * 100);
}

/** Poll while the worker has work in flight. */
export function shouldPollVectorStatus(status: VectorSearchStatusSchema | undefined): boolean {
  if (!status) {
    return false;
  }
  return (
    status.stale_chunks > 0 ||
    status.worker_state === "building" ||
    (status.wanted_index !== null && !status.index_ready)
  );
}
