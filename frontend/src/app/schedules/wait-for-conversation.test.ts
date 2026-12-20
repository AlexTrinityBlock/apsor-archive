// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { waitForConversation } from "./wait-for-conversation";

const noSleep = () => Promise.resolve();

describe("waitForConversation", () => {
  test("a known conversation needs no look", async () => {
    let looks = 0;
    const id = await waitForConversation(7, () => {
      looks += 1;
      return Promise.resolve({ conversation_id: 9 });
    });
    expect(id).toBe(7);
    expect(looks).toBe(0);
  });

  test("looks until the first run's conversation appears", async () => {
    const answers = [null, null, 42];
    let looks = 0;
    const id = await waitForConversation(
      null,
      () => Promise.resolve({ conversation_id: answers[looks++] ?? null }),
      { sleep: noSleep },
    );
    expect(id).toBe(42);
    expect(looks).toBe(3);
  });

  test("gives up after the timeout", async () => {
    let looks = 0;
    const id = await waitForConversation(
      null,
      () => {
        looks += 1;
        return Promise.resolve({ conversation_id: null });
      },
      { intervalMs: 1_000, timeoutMs: 5_000, sleep: noSleep },
    );
    expect(id).toBeNull();
    expect(looks).toBe(5);
  });

  test("stops when aborted or when a look fails", async () => {
    const controller = new AbortController();
    controller.abort();
    expect(
      await waitForConversation(null, () => Promise.resolve({ conversation_id: 1 }), {
        signal: controller.signal,
        sleep: noSleep,
      }),
    ).toBeNull();
    expect(
      await waitForConversation(null, () => Promise.reject(new Error("offline")), {
        sleep: noSleep,
      }),
    ).toBeNull();
  });
});
