/**
 * Locale-free string and path helpers.
 *
 * Dates, times, numbers, relative times, and byte sizes are formatted for the
 * active locale by `useI18n()` (`src/app/i18n/format.ts`), never here.
 */

export function truncate(value: string, maxLength: number): string {
  const compact = value.replace(/\s+/g, " ").trim();
  if (compact.length <= maxLength) {
    return compact;
  }
  return `${compact.slice(0, Math.max(0, maxLength - 1)).trimEnd()}\u2026`;
}

export function basename(path: string): string {
  const segments = path.split("/").filter(Boolean);
  return segments.at(-1) ?? path;
}

export function parentPath(path: string): string {
  const segments = path.split("/").filter(Boolean);
  if (segments.length <= 1) {
    return "/";
  }
  return `/${segments.slice(0, -1).join("/")}`;
}

export function pathSegments(path: string): string[] {
  return path.split("/").filter(Boolean);
}

export function humanFileKind(path: string): string {
  const name = basename(path);
  const dot = name.lastIndexOf(".");
  return dot >= 0 ? name.slice(dot + 1).toLowerCase() : "text";
}
