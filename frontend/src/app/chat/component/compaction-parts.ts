/**
 * Parse the provider-visible text of a `pi.compaction` entry into its parts,
 * so the compaction card can show everything the model receives.
 *
 * The backend writes strict XML: `<compaction>`, then an optional
 * `<user_requests count>` with `<request n entry_id truncated?>` items and an
 * optional `<omitted_requests count first_entry_id? last_entry_id? />`, then
 * `<summary>`, then an optional `<last_user_input label? entry_id? truncated?>`.
 * Older entries lack some elements or attributes; a missing part is `null`.
 * Text before `<compaction>` (an operator template on forced compactions) is
 * kept as `preamble`.
 */

/** The marker the backend appends to a value it cut. */
export const TRUNCATION_MARKER = "[truncated]";

export interface CompactionRequest {
  readonly n: number | null;
  readonly entryId: number | null;
  readonly truncated: boolean;
  readonly text: string;
}

export interface CompactionOmitted {
  readonly count: number;
  readonly firstEntryId: number | null;
  readonly lastEntryId: number | null;
}

export interface CompactionLatest {
  readonly entryId: number | null;
  readonly truncated: boolean;
  readonly text: string;
}

export interface CompactionParts {
  readonly preamble: string | null;
  readonly requestCount: number | null;
  readonly requests: readonly CompactionRequest[];
  readonly omitted: CompactionOmitted | null;
  readonly summary: string | null;
  readonly summaryTruncated: boolean;
  readonly latest: CompactionLatest | null;
}

function unescapeXml(value: string): string {
  return value
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&quot;", '"')
    .replaceAll("&apos;", "'")
    .replaceAll("&amp;", "&");
}

function parseAttributes(raw: string): Record<string, string> {
  const result: Record<string, string> = {};
  let position = 0;
  for (;;) {
    const equals = raw.indexOf('="', position);
    if (equals < 0) {
      return result;
    }
    const valueEnd = raw.indexOf('"', equals + 2);
    if (valueEnd < 0) {
      return result;
    }
    const nameStart = raw.lastIndexOf(" ", equals) + 1;
    const name = raw.slice(nameStart, equals).trim();
    if (name.length > 0) {
      result[name] = unescapeXml(raw.slice(equals + 2, valueEnd));
    }
    position = valueEnd + 1;
  }
}

function intAttribute(attributes: Record<string, string>, name: string): number | null {
  const value = attributes[name];
  if (value === undefined || value.length === 0) {
    return null;
  }
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed >= 0 ? parsed : null;
}

function endsTruncated(text: string): boolean {
  return text.trimEnd().endsWith(TRUNCATION_MARKER);
}

interface FoundElement {
  readonly attributes: Record<string, string>;
  readonly inner: string;
  readonly end: number;
}

/** Find the first `<tag>` or `<tag attr...>` element at or after `from`. */
function findElement(content: string, tag: string, from = 0): FoundElement | null {
  let start = content.indexOf(`<${tag}`, from);
  while (start >= 0) {
    const next = content.charAt(start + tag.length + 1);
    if (next === ">" || next === " ") {
      break;
    }
    start = content.indexOf(`<${tag}`, start + 1);
  }
  if (start < 0) {
    return null;
  }
  const openEnd = content.indexOf(">", start);
  if (openEnd < 0) {
    return null;
  }
  const close = `</${tag}>`;
  const closeAt = content.indexOf(close, openEnd + 1);
  if (closeAt < 0) {
    return null;
  }
  return {
    attributes: parseAttributes(content.slice(start + tag.length + 1, openEnd)),
    inner: content.slice(openEnd + 1, closeAt),
    end: closeAt + close.length,
  };
}

/** Split a compaction entry's text into the parts the model reads. */
export function parseCompaction(content: string): CompactionParts {
  const start = content.indexOf("<compaction>");
  const preambleText = start > 0 ? content.slice(0, start).trim() : "";
  const body = start >= 0 ? content.slice(start) : content;

  const block = findElement(body, "user_requests");
  const requests: CompactionRequest[] = [];
  let omitted: CompactionOmitted | null = null;
  if (block !== null) {
    let item = findElement(block.inner, "request");
    while (item !== null) {
      requests.push({
        n: intAttribute(item.attributes, "n"),
        entryId: intAttribute(item.attributes, "entry_id"),
        truncated: item.attributes.truncated === "true",
        text: unescapeXml(item.inner),
      });
      item = findElement(block.inner, "request", item.end);
    }
    const omittedAt = block.inner.indexOf("<omitted_requests");
    if (omittedAt >= 0) {
      const omittedEnd = block.inner.indexOf("/>", omittedAt);
      const attributes = parseAttributes(
        block.inner.slice(omittedAt + "<omitted_requests".length, omittedEnd),
      );
      omitted = {
        count: intAttribute(attributes, "count") ?? 0,
        firstEntryId: intAttribute(attributes, "first_entry_id"),
        lastEntryId: intAttribute(attributes, "last_entry_id"),
      };
    }
  }

  const summaryElement = findElement(body, "summary");
  const summary = summaryElement === null ? null : unescapeXml(summaryElement.inner);

  const latestElement = findElement(body, "last_user_input");
  const latest =
    latestElement === null
      ? null
      : (() => {
          const text = unescapeXml(latestElement.inner);
          return {
            entryId: intAttribute(latestElement.attributes, "entry_id"),
            truncated:
              latestElement.attributes.truncated === "true" || endsTruncated(text),
            text,
          };
        })();

  return {
    preamble: preambleText.length > 0 ? preambleText : null,
    requestCount:
      block === null ? null : intAttribute(block.attributes, "count") ?? requests.length,
    requests,
    omitted,
    summary,
    summaryTruncated: summary !== null && endsTruncated(summary),
    latest,
  };
}
