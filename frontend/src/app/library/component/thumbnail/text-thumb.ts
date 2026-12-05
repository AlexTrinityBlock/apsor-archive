import { thumbKindFor } from "./thumb-kind";

/**
 * Text-first library tiles. Markdown and plain-text files (not CSV, which keeps
 * its table snapshot) paint their excerpt from `getFilePreviewText` as a
 * miniature page instead of the drawn snapshot image: a text skeleton while it
 * loads, the page when it is ready, and the type tile when no excerpt exists
 * (extraction failed, the file is still processing, or the request failed).
 */
export type TextThumbState =
  | { readonly status: "loading" }
  | {
      readonly status: "ready";
      readonly text: string;
      readonly markdown: boolean;
      readonly truncated: boolean;
    }
  | { readonly status: "unavailable" };

function extensionOf(rawPath: string): string {
  const name = rawPath.slice(rawPath.lastIndexOf("/") + 1).toLowerCase();
  const dot = name.lastIndexOf(".");
  return dot >= 0 ? name.slice(dot) : "";
}

/**
 * Whether a library file's tile is its live text excerpt, never an image.
 *
 * SVG is the one text-classified format the server rasterizes: with a server
 * thumbnail it paints that picture, and without one (not yet backfilled, too
 * large, or the render failed) it keeps the text excerpt. The original is
 * never loaded into an image on the client.
 */
export function usesLiveText(rawPath: string, hasServerThumbnail = false): boolean {
  if (hasServerThumbnail && extensionOf(rawPath) === ".svg") {
    return false;
  }
  const kind = thumbKindFor(rawPath);
  return (kind === "markdown" || kind === "text") && extensionOf(rawPath) !== ".csv";
}

interface PreviewQueryView {
  readonly isError: boolean;
  readonly data?: { readonly text?: string | null; readonly truncated?: boolean };
}

/** Reduce the preview-text query (and whether an original exists) to a tile state. */
export function textThumbState(
  rawPath: string,
  hasOriginal: boolean,
  query: PreviewQueryView,
): TextThumbState {
  if (!hasOriginal || query.isError) {
    return { status: "unavailable" };
  }
  if (query.data === undefined) {
    return { status: "loading" };
  }
  const text = query.data.text;
  if (typeof text !== "string" || text.trim().length === 0) {
    return { status: "unavailable" };
  }
  return {
    status: "ready",
    text,
    markdown: thumbKindFor(rawPath) === "markdown",
    truncated: query.data.truncated === true,
  };
}
