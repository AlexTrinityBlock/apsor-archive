/**
 * How the librarian names one file: `file:<id>`, the same reference its tool
 * listings use (`file:<id> <path>`). A machine token, never translated.
 */
export function fileRefText(fileId: number): string {
  return `file:${fileId}`;
}
