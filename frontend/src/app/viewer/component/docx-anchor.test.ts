// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  ANCHOR_NEEDLE_CHARS,
  DOCX_ANCHOR_CLASS,
  DOCX_ANCHOR_OFFSET,
  anchorMatchKey,
  anchorNeedles,
  docxSearchScopes,
  findAnchorElement,
  jumpToDocxAnchor,
  locateDocxAnchor,
} from "./docx-anchor";

describe("anchorMatchKey", () => {
  test("folds case, width, and whitespace", () => {
    expect(anchorMatchKey("  Hello\tWorld \n")).toBe("helloworld");
    expect(anchorMatchKey("ＡＢＣ　１２３")).toBe("abc123");
    expect(anchorMatchKey("a\u00a0b\u200bc")).toBe("abc");
    expect(anchorMatchKey("家族 的 記憶")).toBe("家族的記憶");
  });
});

describe("anchorNeedles", () => {
  test("uses prefixes of the first paragraph lines", () => {
    const long = "The plum tree in the courtyard was planted by grandfather in 1962 after the flood.";
    const needles = anchorNeedles(`\n\n${long}\nSecond paragraph of the chunk.`);
    expect(needles[0]).toBe(
      Array.from(anchorMatchKey(long)).slice(0, ANCHOR_NEEDLE_CHARS).join(""),
    );
    expect(needles[1]).toBe(anchorMatchKey("Second paragraph of the chunk."));
  });

  test("skips short paragraph tails and prefers paragraphs over table rows", () => {
    const needles = anchorNeedles("ing.\nName | Born | Place\nA real paragraph line here.");
    // "ing." is a tail and the row's first cell "Name" is too short to trust.
    expect(needles).toEqual([anchorMatchKey("A real paragraph line here.")]);
  });

  test("falls back to a table row's first non-empty cell", () => {
    expect(anchorNeedles(" | Grandmother Lin | 1931")).toEqual([anchorMatchKey("Grandmother Lin")]);
  });

  test("never splits a code point", () => {
    const text = "家".repeat(80);
    const [needle] = anchorNeedles(text);
    expect(Array.from(needle)).toHaveLength(ANCHOR_NEEDLE_CHARS);
  });

  test("is empty without usable text", () => {
    expect(anchorNeedles(null)).toEqual([]);
    expect(anchorNeedles("   \n  ")).toEqual([]);
    expect(anchorNeedles("short")).toEqual([]);
  });
});

describe("findAnchorElement", () => {
  const paragraphs = [
    "Chapter one",
    "The PLUM  tree in the courtyard was planted by grandfather.",
    "Later the plum tree in the courtyard was planted again.",
  ];
  const identity = (value: string) => value;

  test("returns the first paragraph containing the needle", () => {
    const needles = anchorNeedles("the plum tree in the courtyard was planted");
    expect(findAnchorElement(paragraphs, needles, identity)).toBe(paragraphs[1]);
  });

  test("tries later needles when the first matches nothing", () => {
    const needles = anchorNeedles("Missing first line entirely\nLater the plum tree in the courtyard");
    expect(findAnchorElement(paragraphs, needles, identity)).toBe(paragraphs[2]);
  });

  test("returns null without a match", () => {
    expect(findAnchorElement(paragraphs, ["nothinghere"], identity)).toBeNull();
    expect(findAnchorElement(paragraphs, [], identity)).toBeNull();
  });
});

describe("docxSearchScopes", () => {
  test("searches an explicit page first, then the document", () => {
    expect(docxSearchScopes(3, true)).toEqual(["page", "document"]);
  });

  test("searches the whole document for a chunk-derived or missing page", () => {
    expect(docxSearchScopes(3, false)).toEqual(["document"]);
    expect(docxSearchScopes(null, true)).toEqual(["document"]);
  });
});

/* A minimal rendered DOCX: pages of paragraphs, a page header, a scroll owner. */

interface FakeParagraph {
  textContent: string;
  inHeader: boolean;
  top: number;
  classes: Set<string>;
}

function fakeParagraph(text: string, top: number, inHeader = false): FakeParagraph {
  return { textContent: text, inHeader, top, classes: new Set() };
}

function asElement(paragraph: FakeParagraph) {
  return {
    get textContent() {
      return paragraph.textContent;
    },
    closest: () => (paragraph.inHeader ? {} : null),
    classList: {
      add: (name: string) => paragraph.classes.add(name),
      remove: (name: string) => paragraph.classes.delete(name),
    },
    getBoundingClientRect: () => ({ top: paragraph.top }),
    paragraph,
  };
}

function fakeDocument(pages: FakeParagraph[][]) {
  const pageElements = pages.map((paragraphs, index) => ({
    querySelectorAll: () => paragraphs.map(asElement),
    getBoundingClientRect: () => ({ top: index * 1000 }),
  }));
  const all = pages.flat();
  const head: unknown[] = [];
  const doc = {
    head: { append: (node: unknown) => head.push(node) },
    getElementById: (id: string) =>
      head.find((node) => (node as { id: string }).id === id) ?? null,
    createElement: () => ({ id: "", textContent: "" }),
    querySelectorAll: (selector: string) => {
      if (selector.includes("section")) {
        return pageElements;
      }
      if (selector === `.${DOCX_ANCHOR_CLASS}`) {
        return all.filter((item) => item.classes.has(DOCX_ANCHOR_CLASS)).map(asElement);
      }
      return all.map(asElement);
    },
  };
  return { doc: doc as unknown as Document, head };
}

function found(element: Element | null): FakeParagraph | null {
  return element === null ? null : (element as unknown as { paragraph: FakeParagraph }).paragraph;
}

describe("locateDocxAnchor", () => {
  const repeated = "Grandmother kept the letters in a tin box under the stairs.";
  const pages = [
    [fakeParagraph("Family letters", 0, true), fakeParagraph(repeated, 100)],
    [fakeParagraph("Family letters", 1000, true), fakeParagraph(repeated, 1100)],
  ];

  test("an explicit page finds the paragraph on that page first", () => {
    const { doc } = fakeDocument(pages);
    const element = locateDocxAnchor(doc, { page: 2, explicitPage: true, chunkText: repeated });
    expect(found(element)).toBe(pages[1][1]);
  });

  test("a chunk-derived page searches the whole document", () => {
    const { doc } = fakeDocument(pages);
    const element = locateDocxAnchor(doc, { page: 2, explicitPage: false, chunkText: repeated });
    expect(found(element)).toBe(pages[0][1]);
  });

  test("falls back to the whole document when the page lacks it", () => {
    const { doc } = fakeDocument([[fakeParagraph(repeated, 100)], [fakeParagraph("Other text on page two.", 1100)]]);
    const element = locateDocxAnchor(doc, { page: 2, explicitPage: true, chunkText: repeated });
    expect(found(element)?.top).toBe(100);
  });

  test("ignores page headers and footers", () => {
    const { doc } = fakeDocument([[fakeParagraph("Family letters of the Lin household", 0, true)]]);
    expect(
      locateDocxAnchor(doc, {
        page: null,
        explicitPage: false,
        chunkText: "Family letters of the Lin household",
      }),
    ).toBeNull();
  });
});

describe("jumpToDocxAnchor", () => {
  function frameFor(doc: Document) {
    const panel = {
      overflowY: "auto",
      scrollTop: 0,
      scrollHeight: 5000,
      clientHeight: 600,
      parentElement: null,
      getBoundingClientRect: () => ({ top: 0 }),
    };
    const frame = {
      contentDocument: doc,
      parentElement: panel,
      getBoundingClientRect: () => ({ top: -panel.scrollTop }),
    } as unknown as HTMLIFrameElement;
    const overflowOf = (element: Element) =>
      (element as unknown as { overflowY?: string }).overflowY ?? "visible";
    return { frame, panel, overflowOf };
  }

  test("scrolls only the owner to the paragraph and marks it", () => {
    const target = fakeParagraph("The tin box held forty-two letters from Keelung.", 1400);
    const { doc, head } = fakeDocument([[fakeParagraph("Intro paragraph text here.", 100)], [target]]);
    const { frame, panel, overflowOf } = frameFor(doc);
    const result = jumpToDocxAnchor(
      frame,
      { page: 1, explicitPage: false, chunkText: target.textContent },
      overflowOf,
    );
    expect(result).toBe("paragraph");
    expect(panel.scrollTop).toBe(1400 - DOCX_ANCHOR_OFFSET);
    expect(target.classes.has(DOCX_ANCHOR_CLASS)).toBe(true);
    expect(head).toHaveLength(1);
  });

  test("falls back to the page when no paragraph matches", () => {
    const { doc } = fakeDocument([[fakeParagraph("Page one text.", 100)], [fakeParagraph("Page two text.", 1100)]]);
    const { frame, panel, overflowOf } = frameFor(doc);
    const result = jumpToDocxAnchor(
      frame,
      { page: 2, explicitPage: true, chunkText: "Nothing like this exists in the document." },
      overflowOf,
    );
    expect(result).toBe("page");
    expect(panel.scrollTop).toBe(1000);
  });

  test("does nothing without a page or a match", () => {
    const { doc } = fakeDocument([[fakeParagraph("Page one text.", 100)]]);
    const { frame, panel, overflowOf } = frameFor(doc);
    expect(
      jumpToDocxAnchor(frame, { page: null, explicitPage: false, chunkText: null }, overflowOf),
    ).toBe("none");
    expect(panel.scrollTop).toBe(0);
  });
});
