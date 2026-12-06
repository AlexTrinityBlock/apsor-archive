// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { parseSseFrame, readSseStream, type SseFrame } from "./sse";

function streamOf(chunks: readonly string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream<Uint8Array>({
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

  test("dispatches an unterminated trailing event when the stream closes", async () => {
    expect(await collect(["event: end\ndata: z"])).toEqual([{ event: "end", data: "z" }]);
  });
});

describe("parseSseFrame", () => {
  test("parses one block and returns null for a comment-only block", () => {
    expect(parseSseFrame("event: e\ndata: d")).toEqual({ event: "e", data: "d" });
    expect(parseSseFrame(": ping")).toBeNull();
  });
});
