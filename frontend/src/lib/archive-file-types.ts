/**
 * The file types the archive accepts, shared by the Library intake and the
 * chat composer. Mirrors the backend `ALLOWED_EXTENSIONS`; the server still
 * decides.
 */

const ALLOWED_EXTENSIONS = [
  ".md",
  ".markdown",
  ".txt",
  ".csv",
  ".json",
  ".jsonl",
  ".toml",
  ".ini",
  ".env",
  ".log",
  ".html",
  ".htm",
  ".svg",
  ".xml",
  ".css",
  ".js",
  ".yaml",
  ".yml",
  ".pdf",
  ".docx",
  ".pptx",
  ".xlsx",
  ".xls",
  ".xlsm",
  ".ods",
  ".jpg",
  ".jpeg",
  ".png",
  ".webp",
] as const;

/** The `accept` attribute of a file input. */
export const ACCEPTED_FILE_TYPES = ALLOWED_EXTENSIONS.join(",");

/** The allowed-type hint shared by the intake dialog and the drag-and-drop tray. */
export const ACCEPTED_FILE_HINT = ALLOWED_EXTENSIONS.join(", ");

/** Returns true when the browser-selected file carries a supported suffix. */
export function isAcceptedFileName(name: string): boolean {
  const lower = name.toLowerCase();
  return ALLOWED_EXTENSIONS.some((extension) => lower.endsWith(extension));
}
