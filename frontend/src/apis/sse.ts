/**
 * Shared Server-Sent Events framing for the fetch-based streams.
 *
 * The agent turn stream and the ingestion progress stream are POST or
 * cookie-authenticated fetches, so they cannot use the browser `EventSource`.
 * Both read their response body here and hand the bytes to
 * `eventsource-parser`, which implements the WHATWG framing rules (BOM strip,
 * `\r`, `\n`, and `\r\n` line endings, comments, `id`, and `retry`). Callers
 * only see the event name and data; neither server stream sends `id` or
 * `retry`, and reconnection stays with each caller.
 */
import { createParser, type EventSourceMessage } from "eventsource-parser";

/** One dispatched SSE event: its name (default `message`) and joined data. */
export interface SseFrame {
  readonly event: string;
  readonly data: string;
}

function toFrame(message: EventSourceMessage): SseFrame {
  return { event: message.event ?? "message", data: message.data };
}

/**
 * Parse one complete SSE event block, without its blank-line delimiter.
 * Returns `null` when the block dispatches no event (for example, comments only).
 */
export function parseSseFrame(raw: string): SseFrame | null {
  let frame: SseFrame | null = null;
  const parser = createParser({
    onEvent(message) {
      frame ??= toFrame(message);
    },
  });
  parser.feed(`${raw}\n\n`);
  return frame;
}

/**
 * Read an SSE response body to its end, calling `onFrame` for each event.
 *
 * A trailing event the server did not terminate with a blank line is still
 * dispatched when the stream closes. Aborting the request rejects the pending
 * read, and the reader lock is always released.
 */
export async function readSseStream(
  body: ReadableStream<Uint8Array>,
  onFrame: (frame: SseFrame) => void,
): Promise<void> {
  const parser = createParser({
    onEvent(message) {
      onFrame(toFrame(message));
    },
  });
  const reader = body.getReader();
  const decoder = new TextDecoder();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      parser.feed(decoder.decode(value, { stream: true }));
    }
    // A closing blank line dispatches an event the server left unterminated,
    // which the spec alone would discard.
    parser.feed(`${decoder.decode()}\n\n`);
  } finally {
    reader.releaseLock();
  }
}
