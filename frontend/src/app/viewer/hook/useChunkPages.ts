import { useReadFile } from "../../generated-apis-types/files/files";
import type { Translate } from "../../i18n";
import { chunkPageRange, pageLabelParts, type PageRange } from "../component/page-target";

/** What the viewer needs from one cited chunk to open at it. */
export interface CitedChunkTarget {
  /** Its pages in the original document; `null` without pages. */
  readonly pages: PageRange | null;
  /** Its indexed text (a DOCX viewer looks for the paragraph it starts in). */
  readonly text: string | null;
}

const NO_TARGET: CitedChunkTarget = { pages: null, text: null };

/**
 * One cited chunk's pages and text.
 *
 * Reads the chunk through the same `readFile` window (`chunk_range: 0`) the
 * cited-passage card uses, so a citation chip, the Citations tab, and the
 * viewer jump share one cached request. Empty while loading, without a chunk,
 * or on error.
 */
export function useCitedChunkTarget(fileId: number, chunk: number | null): CitedChunkTarget {
  const enabled = chunk !== null && chunk > 0 && fileId > 0;
  const query = useReadFile(
    fileId,
    chunk ?? 1,
    { chunk_range: 0 },
    { query: { enabled, retry: false, staleTime: 60_000 } },
  );
  if (!enabled || !query.data) {
    return NO_TARGET;
  }
  const cited = query.data.chunks.find((item) => item.chunk === chunk) ?? null;
  if (cited === null) {
    return NO_TARGET;
  }
  const text = cited.content.trim().length > 0 ? cited.content : null;
  return { pages: chunkPageRange(cited), text };
}

/**
 * The pages of the original document one cited chunk came from: `null` while
 * loading, without a chunk, or when the chunk has no pages (non-paged
 * formats, older indexes).
 */
export function useChunkPages(fileId: number, chunk: number | null): PageRange | null {
  return useCitedChunkTarget(fileId, chunk).pages;
}

/** "p. N" or "pp. N–M" in the reader's language. */
export function formatPageLabel(range: PageRange, t: Translate): string {
  const label = pageLabelParts(range);
  return t(label.key, label.values);
}
