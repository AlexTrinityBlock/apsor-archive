// @ts-expect-error Bun provides this module at test time.
import { describe, expect, test } from "bun:test";

import {
  isMemoryMiss,
  memoryPoolOf,
  memorySubjectHint,
  otherMemorySubject,
  resolveMemoryRead,
  type MemoryReadState,
} from "./subject";

const miss = { status: 404, code: "memory_not_found" };
const down = { status: 503, code: "service_unavailable" };
const idle: MemoryReadState<string> = { data: undefined, error: null, pending: false };
const waiting: MemoryReadState<string> = { data: undefined, error: null, pending: true };
const missed: MemoryReadState<string> = { data: undefined, error: miss, pending: false };

describe("memory subject hints", () => {
  test("story memories are read through the agent's pool", () => {
    expect(memorySubjectHint("agent")).toBe("agent");
    expect(memorySubjectHint("story")).toBe("agent");
    expect(memorySubjectHint("user")).toBe("user");
    expect(memorySubjectHint(undefined)).toBeNull();
    expect(memorySubjectHint("other")).toBeNull();
  });

  test("a read row names its own pool", () => {
    expect(memoryPoolOf({ subject: "agent", is_story: false })).toBe("agent");
    expect(memoryPoolOf({ subject: "story", is_story: true })).toBe("agent");
    expect(memoryPoolOf({ subject: "user", is_story: true })).toBe("agent");
    expect(memoryPoolOf({ subject: "user" })).toBe("user");
    expect(memoryPoolOf({})).toBe("user");
  });

  test("the fallback pool is the other one", () => {
    expect(otherMemorySubject("user")).toBe("agent");
    expect(otherMemorySubject("agent")).toBe("user");
  });

  test("only a 404 is a miss worth asking the other pool about", () => {
    expect(isMemoryMiss(miss)).toBe(true);
    expect(isMemoryMiss(down)).toBe(false);
    expect(isMemoryMiss(null)).toBe(false);
    expect(isMemoryMiss(new Error("offline"))).toBe(false);
  });
});

describe("resolveMemoryRead", () => {
  test("the hinted pool answers first", () => {
    const resolved = resolveMemoryRead(
      "user",
      { data: "mine", error: null, pending: false },
      idle,
    );
    expect(resolved).toEqual({
      data: "mine",
      error: null,
      loading: false,
      subject: "user",
      onFallback: false,
    });
  });

  test("a miss among the person's memories reads the agent's", () => {
    const resolved = resolveMemoryRead("user", missed, {
      data: "agent note",
      error: null,
      pending: false,
    });
    expect(resolved.data).toBe("agent note");
    expect(resolved.subject).toBe("agent");
    expect(resolved.onFallback).toBe(true);
    expect(resolved.error).toBeNull();
  });

  test("an agent hint that misses falls back to the person's", () => {
    const resolved = resolveMemoryRead("agent", missed, {
      data: "theirs",
      error: null,
      pending: false,
    });
    expect(resolved.subject).toBe("user");
  });

  test("stays loading until the fallback answers", () => {
    expect(resolveMemoryRead("user", waiting, idle).loading).toBe(true);
    expect(resolveMemoryRead("user", missed, idle).loading).toBe(true);
    expect(resolveMemoryRead("user", missed, waiting).loading).toBe(true);
  });

  test("a disabled read is neither loading nor failed", () => {
    expect(resolveMemoryRead("user", idle, idle)).toEqual({
      data: undefined,
      error: null,
      loading: false,
      subject: "user",
      onFallback: false,
    });
  });

  test("a failure other than a miss never asks the other pool", () => {
    const resolved = resolveMemoryRead(
      "user",
      { data: undefined, error: down, pending: false },
      idle,
    );
    expect(resolved.error).toBe(down);
    expect(resolved.loading).toBe(false);
    expect(resolved.onFallback).toBe(false);
  });

  test("two misses report the first; a fallback outage reports the outage", () => {
    const both = resolveMemoryRead("user", missed, {
      data: undefined,
      error: { status: 404 },
      pending: false,
    });
    expect(both.error).toBe(miss);
    expect(both.subject).toBe("user");
    expect(both.onFallback).toBe(true);

    const outage = resolveMemoryRead("user", missed, {
      data: undefined,
      error: down,
      pending: false,
    });
    expect(outage.error).toBe(down);
  });
});
