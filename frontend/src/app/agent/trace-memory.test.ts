// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { readResource, resourceHref } from "../chat/types";
import { itemResourceTarget, viewerHref, type TraceItem } from "./trace";

function toolItem(
  tool: string,
  args: Record<string, unknown> | null,
  data: Record<string, unknown> | null,
): TraceItem {
  return {
    id: `call-${tool}`,
    kind: "tool",
    name: tool,
    tool,
    step: 1,
    status: "ok",
    arguments: args,
    data,
    durationMs: null,
    errorCode: null,
    detail: null,
    resource: readResource(data?.resource),
    entryId: null,
    text: null,
    createdAt: null,
    live: false,
  };
}

describe("memory cards carry their pool", () => {
  test("a card's subject chooses the reader", () => {
    const agent = readResource({ resource_type: "memory", resource_id: 2795, subject: "agent" });
    expect(agent?.memorySubject).toBe("agent");
    expect(agent ? resourceHref(agent) : null).toBe("/library/memories/2795?subject=agent");

    const story = readResource({ resource_type: "memory", resource_id: 7, subject: "story" });
    expect(story?.memorySubject).toBe("agent");

    const mine = readResource({ resource_type: "memory", resource_id: 3, subject: "user" });
    expect(mine ? resourceHref(mine) : null).toBe("/library/memories/3");
  });

  test("older cards and files carry no subject", () => {
    expect(readResource({ resource_type: "memory", resource_id: 3 })?.memorySubject).toBeNull();
    expect(
      readResource({ resource_type: "file", resource_id: 3, subject: "agent" })?.memorySubject,
    ).toBeNull();
  });
});

describe("trace memory targets", () => {
  test("a self-scope read opens the agent's reader", () => {
    const target = itemResourceTarget(
      toolItem("read_memory", { memory_id: 2795, scope: "self" }, { memory_id: 2795 }),
    );
    expect(target?.subject).toBe("agent");
    expect(target ? viewerHref(target) : null).toBe("/library/memories/2795?subject=agent");
  });

  test("an archive read and a plain save stay with the person's memories", () => {
    const read = itemResourceTarget(toolItem("read_memory", { memory_id: 4 }, { memory_id: 4 }));
    expect(read?.subject).toBe("user");
    expect(read ? viewerHref(read) : null).toBe("/library/memories/4");
  });

  test("save_memory follows its subject", () => {
    const target = itemResourceTarget(
      toolItem("save_memory", { content: "x", subject: "agent" }, { memory_id: 9, subject: "agent" }),
    );
    expect(target?.subject).toBe("agent");
  });

  test("a presented card keeps the subject it was given", () => {
    const target = itemResourceTarget(
      toolItem("present_resource", null, {
        resource: { resource_type: "memory", resource_id: 5, subject: "story" },
      }),
    );
    expect(target?.subject).toBe("agent");
  });

  test("a citation target without a subject keeps the plain reader URL", () => {
    expect(viewerHref({ type: "memory", id: 12, chunk: null, title: null })).toBe(
      "/library/memories/12",
    );
  });
});
