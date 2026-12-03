// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  DOCX_FIT_GUTTER,
  DOCX_OPTIONS,
  DOCX_VIEWER_OPTIONS,
  docxFitScale,
  findVerticalScrollOwner,
  scrollToDocxPage,
} from "./docx-config";

describe("docxFitScale", () => {
  test("never scales a page up", () => {
    expect(docxFitScale(1200, 816)).toBe(1);
  });

  test("scales an A4/Letter page down to fit a phone-width frame", () => {
    const scale = docxFitScale(342, 816);
    expect(scale).toBeLessThan(1);
    expect(816 * scale).toBeLessThanOrEqual(342 - DOCX_FIT_GUTTER * 2 + 1);
  });

  test("falls back to 1 for unmeasured sizes", () => {
    expect(docxFitScale(0, 816)).toBe(1);
    expect(docxFitScale(342, 0)).toBe(1);
  });
});

interface FakeBox {
  overflowY: string;
  scrollTop: number;
  scrollHeight: number;
  clientHeight: number;
  top: number;
  parentElement: FakeBox | null;
  getBoundingClientRect: () => { top: number };
}

function box(
  overflowY: string,
  parentElement: FakeBox | null,
  { top = 0, scrollHeight = 100, clientHeight = 100 } = {},
): FakeBox {
  const node: FakeBox = {
    overflowY,
    scrollTop: 0,
    scrollHeight,
    clientHeight,
    top,
    parentElement,
    getBoundingClientRect: () => ({ top: node.top - node.scrollTop }),
  };
  return node;
}

const overflowOf = (element: Element) => (element as unknown as FakeBox).overflowY;

describe("findVerticalScrollOwner", () => {
  test("skips overflow-hidden layout containers and non-overflowing panels", () => {
    const page = box("hidden", null, { scrollHeight: 2000, clientHeight: 800 });
    const panel = box("auto", page, { scrollHeight: 3000, clientHeight: 600 });
    const idle = box("auto", panel, { scrollHeight: 300, clientHeight: 300 });
    const inner = box("visible", idle);
    expect(findVerticalScrollOwner(inner as unknown as Element, overflowOf)).toBe(
      panel as unknown as HTMLElement,
    );
  });

  test("returns null when only overflow-hidden ancestors overflow", () => {
    const page = box("hidden", null, { scrollHeight: 2000, clientHeight: 800 });
    const inner = box("visible", page);
    expect(findVerticalScrollOwner(inner as unknown as Element, overflowOf)).toBeNull();
  });
});

describe("scrollToDocxPage", () => {
  // A chat page (overflow hidden) holding a scrolling panel that holds the
  // frame. Each rendered page is 400px tall with a 10px gap.
  function fakeLayout(count: number) {
    const page = box("hidden", null, { scrollHeight: 2000, clientHeight: 800 });
    const panel = box("auto", page, { top: 200, scrollHeight: 4000, clientHeight: 600 });
    const holder = box("visible", panel);
    const pages = Array.from({ length: count }, (_, index) => ({
      getBoundingClientRect: () => ({ top: index * 410 }),
    }));
    const frame = {
      contentDocument: { querySelectorAll: () => pages },
      parentElement: holder,
      // The frame starts 50px below the panel's top and moves with its scroll.
      getBoundingClientRect: () => ({ top: 250 - panel.scrollTop }),
    } as unknown as HTMLIFrameElement;
    return { frame, page, panel };
  }

  test("scrolls only the panel so the requested page reaches its top", () => {
    const { frame, page, panel } = fakeLayout(5);
    expect(scrollToDocxPage(frame, 3, overflowOf)).toBe(true);
    expect(panel.scrollTop).toBe(50 + 2 * 410);
    expect(page.scrollTop).toBe(0);
  });

  test("clamps a page beyond the rendered layout to the last page", () => {
    const { frame, panel } = fakeLayout(2);
    expect(scrollToDocxPage(frame, 9, overflowOf)).toBe(true);
    expect(panel.scrollTop).toBe(50 + 410);
  });

  test("does nothing without rendered pages", () => {
    const { frame, page, panel } = fakeLayout(0);
    expect(scrollToDocxPage(frame, 1, overflowOf)).toBe(false);
    expect(panel.scrollTop).toBe(0);
    expect(page.scrollTop).toBe(0);
  });

  test("only the viewer honours Word's rendered page breaks", () => {
    expect(DOCX_VIEWER_OPTIONS.ignoreLastRenderedPageBreak).toBe(false);
    expect("ignoreLastRenderedPageBreak" in DOCX_OPTIONS).toBe(false);
  });
});
