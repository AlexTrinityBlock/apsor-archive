// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { parseSseFrame, readSseStream, type SseFrame } from "./sse";

function streamOf(chunks: readonly string[]): ReadableStream<Uint8Array<ArrayBuffer>> {
  const encoder = new TextEncoder();
  return new ReadableStream<Uint8Array<ArrayBuffer>>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      controller.close();
    },
  });
}

async function collect(chunks: readonly string[]): Promise<SseFrame[]> {
  const frames: SseFrame[] = [];
  await readSseStream(streamOf(chunks), (frame) => frames.push(frame));
  return frames;
}

describe("readSseStream", () => {
  test("reports comment lines to onComment without dispatching them", async () => {
    const frames: SseFrame[] = [];
    const comments: string[] = [];
    await readSseStream(
      streamOf([": keepalive\n\n", "event: progress\ndata: 1\n\n"]),
      (frame) => frames.push(frame),
      { onComment: (comment) => comments.push(comment) },
    );
    expect(frames).toEqual([{ event: "progress", data: "1" }]);
    expect(comments.map((comment) => comment.trim())).toEqual(["keepalive"]);
  });

  test("strips a leading BOM and defaults the event name", async () => {
    expect(await collect(["﻿data: {\"a\":1}\n\n"])).toEqual([
      { event: "message", data: '{"a":1}' },
    ]);
  });

  test("handles mixed line endings split across chunk boundaries", async () => {
    const frames = await collect([
      "event: delta\r",
      "\ndata: one\r\n\r",
      "\nevent: done\rdata: two\r\r",
      "event: last\ndata: a\ndata: b\n\n",
    ]);
    expect(frames).toEqual([
      { event: "delta", data: "one" },
      { event: "done", data: "two" },
      { event: "last", data: "a\nb" },
    ]);
  });

  test("ignores comments, id, and retry fields", async () => {
    const frames = await collect([": keep-alive\n\nid: 7\nretry: 1000\nevent: x\ndata: y\n\n"]);
    expect(frames).toEqual([{ event: "x", data: "y" }]);
  });

  test("drops an unterminated trailing event, as the spec requires", async () => {
    expect(await collect(["event: ok\ndata: y\n\nevent: end\ndata: z"])).toEqual([
      { event: "ok", data: "y" },
    ]);
  });

  test("rejects with the body's error, such as an abort", async () => {
    const abort = new DOMException("The operation was aborted.", "AbortError");
    const encoder = new TextEncoder();
    const body = new ReadableStream<Uint8Array<ArrayBuffer>>({
      start(controller) {
        controller.enqueue(encoder.encode("data: first\n\n"));
      },
      pull(controller) {
        controller.error(abort);
      },
    });
    const frames: SseFrame[] = [];
    let caught: unknown = null;
    try {
      await readSseStream(body, (frame) => frames.push(frame));
    } catch (error) {
      caught = error;
    }
    expect(caught).toBe(abort);
    expect(frames).toEqual([{ event: "message", data: "first" }]);
  });

  test("cancels the body when the consumer throws", async () => {
    const failure = new Error("consumer failed");
    const encoder = new TextEncoder();
    let cancelled: unknown = null;
    const body = new ReadableStream<Uint8Array<ArrayBuffer>>({
      start(controller) {
        controller.enqueue(encoder.encode("data: first\n\n"));
      },
      cancel(reason) {
        cancelled = reason;
      },
    });
    let caught: unknown = null;
    try {
      await readSseStream(body, () => {
        throw failure;
      });
    } catch (error) {
      caught = error;
    }
    expect(caught).toBe(failure);
    // The cancellation reaches the source body through both pipes.
    expect(cancelled).toBe(failure);
  });
});

describe("parseSseFrame", () => {
  test("parses one block and returns null for a comment-only block", () => {
    expect(parseSseFrame("event: e\ndata: d")).toEqual({ event: "e", data: "d" });
    expect(parseSseFrame(": ping")).toBeNull();
  });
});
