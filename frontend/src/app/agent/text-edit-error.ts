import type { JsonRecord } from "../chat/types";
import { isRecord, stringValue } from "../chat/types";

/**
 * The original text a failed `text_edit` points at, for the inspector.
 *
 * From archive-tools-v38 a match error lists places by character offsets:
 * the exact original text of a whitespace-insensitive match, or the nearest
 * similar window. Older results stored one quoted `current_text`. The text
 * is the file's own, shown verbatim; an ambiguous match lists only context.
 */
export function textEditLocatedText(data: JsonRecord | null): string | null {
  if (!data) {
    return null;
  }
  const legacy = stringValue(data.current_text);
  if (legacy !== null) {
    return legacy;
  }
  for (const key of ["whitespace_matches", "candidates"]) {
    const list = data[key];
    if (Array.isArray(list)) {
      const first: unknown = list[0];
      const text = isRecord(first) ? stringValue(first.text) : null;
      if (text !== null) {
        return text;
      }
    }
  }
  return null;
}
