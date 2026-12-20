// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  anchoredScrollTop,
  distanceFromBottom,
  followAfterScroll,
  isNearBottom,
  isUnstickKey,
  isUpwardWheel,
} from "./scroll-follow";

describe("scroll follow", () => {
  test("measures the distance from the bottom", () => {
    expect(
      distanceFromBottom({ scrollHeight: 1000, scrollTop: 600, clientHeight: 300 }),
    ).toBe(100);
    expect(
      distanceFromBottom({ scrollHeight: 300, scrollTop: 0, clientHeight: 400 }),
    ).toBe(0);
  });

  test("re-sticks only close to the bottom", () => {
    expect(
      isNearBottom({ scrollHeight: 1000, scrollTop: 680, clientHeight: 300 }),
    ).toBe(true);
    expect(
      isNearBottom({ scrollHeight: 1000, scrollTop: 600, clientHeight: 300 }),
    ).toBe(false);
  });

  test("recognizes reading-upward intent", () => {
    expect(isUnstickKey("PageUp")).toBe(true);
    expect(isUnstickKey("Home")).toBe(true);
    expect(isUnstickKey("End")).toBe(false);
    expect(isUpwardWheel(-3)).toBe(true);
    expect(isUpwardWheel(4)).toBe(false);
  });

  test("keeps the reader anchored when older rows are prepended", () => {
    expect(anchoredScrollTop({ scrollHeight: 1000, scrollTop: 0 }, 1600)).toBe(600);
    expect(anchoredScrollTop({ scrollHeight: 1000, scrollTop: 250 }, 1000)).toBe(250);
  });
});

describe("followAfterScroll", () => {
  test("a pin to the end keeps following", () => {
    expect(
      followAfterScroll(true, { scrollHeight: 900, scrollTop: 580, clientHeight: 320 }, 400),
    ).toBe(true);
  });

  test("scrolling up away from the end detaches", () => {
    expect(
      followAfterScroll(true, { scrollHeight: 900, scrollTop: 300, clientHeight: 320 }, 580),
    ).toBe(false);
  });

  test("scrolling down short of the end keeps the reader detached", () => {
    expect(
      followAfterScroll(false, { scrollHeight: 900, scrollTop: 400, clientHeight: 320 }, 300),
    ).toBe(false);
  });

  test("returning to the end re-attaches", () => {
    expect(
      followAfterScroll(false, { scrollHeight: 900, scrollTop: 570, clientHeight: 320 }, 300),
    ).toBe(true);
  });
});
