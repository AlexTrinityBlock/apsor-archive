import { useGetUploadLimit } from "../../generated-apis-types/files/files";
import { useI18n } from "../../i18n";
import { DEFAULT_MAX_UPLOAD_BYTES } from "../component/library-utils";

/** The per-file upload limit root sets in Settings, for the pre-check and copy. */
export interface UploadLimit {
  /** The limit in bytes, or `null` until it loads (the server still enforces it). */
  readonly bytes: number | null;
  /** The limit formatted for copy; the server default until it loads. */
  readonly label: string;
}

export function useUploadLimit(): UploadLimit {
  const { formatBytes } = useI18n();
  const query = useGetUploadLimit({ query: { staleTime: 60_000 } });
  const bytes = query.data?.max_upload_bytes ?? null;
  return { bytes, label: formatBytes(bytes ?? DEFAULT_MAX_UPLOAD_BYTES) };
}

/** Whether a picked file is over a loaded limit; an unknown limit never rejects. */
export function isOverUploadLimit(size: number, limit: number | null): boolean {
  return limit !== null && size > limit;
}
