/**
 * Shared Server-Sent Events framing for the fetch-based streams.
 *
 * The agent turn stream and the ingestion progress stream use `fetch`, not the
 * browser `EventSource`: an agent turn POSTs a JSON body, every failure must
 * be read from the HTTP status into `ApiError` (and a `401` dispatches the
 * unauthorized event), and an `AbortController` cancels the request. Both read
 * their response body here through `eventsource-parser`, which implements the
 * WHATWG framing rules (BOM strip, `\r`, `\n`, and `\r\n` line endings,
 * comments, `id`, and `retry`). Callers only see the event name and data;
 * neither server stream sends `id` or `retry`, and reconnection stays with
 * each caller.
 */
import { createParser, type EventSourceMessage } from "eventsource-parser";
import { EventSourceParserStream } from "eventsource-parser/stream";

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

/** Optional observers of a stream beyond its events. */
export interface ReadSseOptions {
  /**
   * Called with each comment line (a `: keepalive`, for example), so a caller
   * can tell a quiet but live stream from a stalled one.
   */
  readonly onComment?: (comment: string) => void;
}

/**
 * Read an SSE response body to its end, calling `onFrame` for each event.
 *
 * Both servers end every event with a blank line, so an event left
 * unterminated at the end of the stream comes only from a mid-frame
 * disconnect and is dropped, as the spec requires. Aborting the request errors
 * the body; the error flows through the pipe and rejects the pending read.
 */
export async function readSseStream(
  body: ReadableStream<BufferSource>,
  onFrame: (frame: SseFrame) => void,
  options: ReadSseOptions = {},
): Promise<void> {
  const reader = body
    .pipeThrough(new TextDecoderStream())
    .pipeThrough(new EventSourceParserStream({ onComment: options.onComment }))
    .getReader();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        return;
      }
      try {
        onFrame(toFrame(value));
      } catch (error) {
        // Cancelling the piped reader cancels the response body too, so a
        // failing consumer does not leave the connection open.
        await reader.cancel(error).catch(() => undefined);
        throw error;
      }
    }
  } finally {
    reader.releaseLock();
  }
}
