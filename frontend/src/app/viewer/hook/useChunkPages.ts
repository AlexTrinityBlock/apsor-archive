import { useReadFile } from "../../generated-apis-types/files/files";
import type { Translate } from "../../i18n";
import { chunkPageRange, pageLabelParts, type PageRange } from "../component/page-target";

/**
 * The pages of the original document one cited chunk came from.
 *
 * Reads the chunk through the same `readFile` window (`chunk_range: 0`) the
 * cited-passage card uses, so a citation chip, the Citations tab, and the
 * viewer jump share one cached request. `null` while loading, without a chunk,
 * or when the chunk has no pages (non-paged formats, older indexes).
 */
export function useChunkPages(fileId: number, chunk: number | null): PageRange | null {
  const enabled = chunk !== null && chunk > 0 && fileId > 0;
  const query = useReadFile(
    fileId,
    chunk ?? 1,
    { chunk_range: 0 },
    { query: { enabled, retry: false, staleTime: 60_000 } },
  );
  if (!enabled || !query.data) {
    return null;
  }
  const cited = query.data.chunks.find((item) => item.chunk === chunk) ?? null;
  return chunkPageRange(cited);
}

/** "p. N" or "pp. N–M" in the reader's language. */
export function formatPageLabel(range: PageRange, t: Translate): string {
  const label = pageLabelParts(range);
  return t(label.key, label.values);
}
