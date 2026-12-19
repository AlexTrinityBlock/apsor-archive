/**
 * Item type for the paper basket's "Item type" column. Pure and locale-free:
 * it picks a type id; the UI turns `trash.type.<id>` into words. File names
 * are never translated.
 */

export type ItemTypeId =
  | "folder"
  | "pdf"
  | "text"
  | "markdown"
  | "word"
  | "excel"
  | "powerpoint"
  | "csv"
  | "json"
  | "html"
  | "xml"
  | "rtf"
  | "epub"
  | "jpeg"
  | "png"
  | "gif"
  | "webp"
  | "svg"
  | "heic"
  | "image"
  | "audio"
  | "mp3"
  | "video"
  | "mp4"
  | "zip"
  | "code"
  | "generic"
  | "genericNoExt";

export interface ItemType {
  readonly id: ItemTypeId;
  /** Upper-cased extension without the dot, for the `generic` type only. */
  readonly ext: string;
}

const BY_MIME: Readonly<Record<string, ItemTypeId>> = {
  "application/pdf": "pdf",
  "text/plain": "text",
  "text/markdown": "markdown",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "word",
  "application/msword": "word",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "excel",
  "application/vnd.ms-excel": "excel",
  "application/vnd.openxmlformats-officedocument.presentationml.presentation": "powerpoint",
  "application/vnd.ms-powerpoint": "powerpoint",
  "text/csv": "csv",
  "application/json": "json",
  "text/html": "html",
  "application/xml": "xml",
  "text/xml": "xml",
  "application/rtf": "rtf",
  "application/epub+zip": "epub",
  "image/jpeg": "jpeg",
  "image/png": "png",
  "image/gif": "gif",
  "image/webp": "webp",
  "image/svg+xml": "svg",
  "image/heic": "heic",
  "audio/mpeg": "mp3",
  "video/mp4": "mp4",
  "application/zip": "zip",
};

const CODE_EXTENSIONS = [
  "py",
  "js",
  "ts",
  "tsx",
  "java",
  "c",
  "cpp",
  "go",
  "rs",
  "sh",
  "sql",
  "yaml",
  "yml",
  "toml",
];

const BY_EXTENSION: Readonly<Record<string, ItemTypeId>> = {
  pdf: "pdf",
  txt: "text",
  md: "markdown",
  markdown: "markdown",
  docx: "word",
  doc: "word",
  xlsx: "excel",
  xls: "excel",
  pptx: "powerpoint",
  ppt: "powerpoint",
  csv: "csv",
  json: "json",
  html: "html",
  htm: "html",
  xml: "xml",
  rtf: "rtf",
  epub: "epub",
  jpg: "jpeg",
  jpeg: "jpeg",
  png: "png",
  gif: "gif",
  webp: "webp",
  svg: "svg",
  heic: "heic",
  heif: "heic",
  mp3: "mp3",
  mp4: "mp4",
  zip: "zip",
  ...Object.fromEntries(CODE_EXTENSIONS.map((ext) => [ext, "code" as const])),
};

/** The lower-cased extension of a file name, or "" when it has none. */
export function extensionOf(name: string): string {
  const base = name.split("/").filter(Boolean).pop() ?? name;
  const dot = base.lastIndexOf(".");
  if (dot <= 0 || dot === base.length - 1) {
    return "";
  }
  return base.slice(dot + 1).toLowerCase();
}

/**
 * Resolution order: folder; exact MIME type; extension; MIME family; then a
 * generic "{EXT} file", or "File" when there is no extension.
 */
export function itemType(
  kind: "file" | "folder",
  mimeType: string | null | undefined,
  name: string,
): ItemType {
  if (kind === "folder") {
    return { id: "folder", ext: "" };
  }
  const mime = (mimeType ?? "").split(";")[0].trim().toLowerCase();
  const byMime = Object.hasOwn(BY_MIME, mime) ? BY_MIME[mime] : undefined;
  if (byMime) {
    return { id: byMime, ext: "" };
  }
  const ext = extensionOf(name);
  const byExt = ext && Object.hasOwn(BY_EXTENSION, ext) ? BY_EXTENSION[ext] : undefined;
  if (byExt) {
    return { id: byExt, ext: "" };
  }
  if (mime.startsWith("image/")) {
    return { id: "image", ext: "" };
  }
  if (mime.startsWith("audio/")) {
    return { id: "audio", ext: "" };
  }
  if (mime.startsWith("video/")) {
    return { id: "video", ext: "" };
  }
  if (mime.startsWith("text/")) {
    return { id: "text", ext: "" };
  }
  return ext ? { id: "generic", ext: ext.toUpperCase() } : { id: "genericNoExt", ext: "" };
}
