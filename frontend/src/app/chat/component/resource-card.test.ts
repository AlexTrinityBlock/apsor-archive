// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import { ToastProvider } from "../../component/Toast";
import { I18nProvider } from "../../i18n";
import { memoryPreviewText, previewMode, ResourceCard, textThumbnailBadge } from "./ResourceCard";
import { pdfThumbPage, showsFirstPage } from "./resource-frame";
import { readResource, type ResourceMeta } from "../types";

const MEMORY_CARD: ResourceMeta = {
  resourceType: "memory",
  resourceId: 7,
  viewerUrl: "/viewer/memory/7",
  title: "Grandmother's plum jam",
  mimeType: null,
  rawFilePath: null,
  chunk: null,
  page: null,
  thumbnail: null,
  excerpt: "Plum jam   uses rock sugar,\n\nstirred slowly for an hour.",
  previewText: null,
  previewTextTruncated: false,
  livePreview: false,
  previewTable: null,
  version: null,
  sizeBytes: null,
  memorySubject: null,
};

/** Render under the app providers with Bun's navigator pinned to English. */
function render(element: ReturnType<typeof createElement>): string {
  const original = (globalThis as { navigator?: unknown }).navigator;
  const pin = (value: unknown) =>
    Object.defineProperty(globalThis, "navigator", {
      value,
      configurable: true,
      writable: true,
    });
  pin({ language: "en", languages: ["en"] });
  try {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { enabled: false } },
    });
    return renderToStaticMarkup(
      createElement(
        I18nProvider,
        null,
        createElement(
          QueryClientProvider,
          { client: queryClient },
          createElement(ToastProvider, null, createElement(MemoryRouter, null, element)),
        ),
      ),
    );
  } finally {
    pin(original);
  }
}

describe("textThumbnailBadge", () => {
  test("uses the presented extension for known text formats", () => {
    expect(textThumbnailBadge("events.jsonl")).toBe("JSONL");
    expect(textThumbnailBadge("settings.toml")).toBe("TOML");
    expect(textThumbnailBadge("settings.ini")).toBe("INI");
    expect(textThumbnailBadge(".env")).toBe("ENV");
    expect(textThumbnailBadge("server.log")).toBe("LOG");
    expect(textThumbnailBadge("notes.txt")).toBe("TXT");
  });

  test("keeps the generic badge for unknown or missing text names", () => {
    expect(textThumbnailBadge("LICENSE")).toBe("TXT");
    expect(textThumbnailBadge("data.unknown")).toBe("TXT");
    expect(textThumbnailBadge(null)).toBe("TXT");
  });
});

describe("memoryPreviewText", () => {
  test("collapses whitespace and keeps short text whole", () => {
    expect(memoryPreviewText("  Plum jam\n\n uses rock sugar.  ")).toBe(
      "Plum jam uses rock sugar.",
    );
  });

  test("clips long text by code point with an ellipsis", () => {
    const clipped = memoryPreviewText("祖母的梅子果醬".repeat(40), 10);
    expect(Array.from(clipped)).toHaveLength(10);
    expect(clipped.endsWith("…")).toBe(true);
    expect(memoryPreviewText("😀".repeat(20), 5)).toBe("😀😀😀😀…");
  });

  test("returns nothing without an excerpt", () => {
    expect(memoryPreviewText(null)).toBe("");
  });

  test("keeps several lines of a memory by default", () => {
    const text = "a".repeat(400);
    expect(memoryPreviewText(text)).toBe(text);
    const clipped = memoryPreviewText("a".repeat(600));
    expect(Array.from(clipped)).toHaveLength(420);
    expect(clipped.endsWith("…")).toBe(true);
  });
});

describe("the presented memory card", () => {
  test("shows the memory's text instead of a picture tile", () => {
    const markup = render(
      createElement(ResourceCard, { resource: MEMORY_CARD, onOpen: () => undefined }),
    );
    expect(markup).toContain("chat-resource chat-resource--memory");
    expect(markup).not.toContain("chat-resource__preview");
    expect(markup).not.toContain("chat-resource__thumb");
    expect(markup).not.toContain("chat-resource__badge");
    expect(markup).toContain("Presented memory");
    expect(markup).toContain("Grandmother&#x27;s plum jam");
    expect(markup).toContain(
      '<span class="chat-resource__memory-text">Plum jam uses rock sugar, stirred slowly for an hour.</span>',
    );
    expect(markup).toContain("chat-resource__memory-action");
  });

  test("keeps the whole card as the button and the reference copy as a sibling", () => {
    const markup = render(
      createElement(ResourceCard, { resource: MEMORY_CARD, onOpen: () => undefined }),
    );
    expect(markup).toMatch(/^<div class="chat-resource-row memory-ref-host"><button/);
    const close = markup.indexOf("</button>");
    expect(markup.indexOf("memory-ref-copy")).toBeGreaterThan(close);
  });

  test("without text it is the title and the open cue, with no empty box", () => {
    const markup = render(
      createElement(ResourceCard, {
        resource: { ...MEMORY_CARD, excerpt: null },
        onOpen: () => undefined,
      }),
    );
    expect(markup).not.toContain("chat-resource__memory-text");
    expect(markup).toContain("chat-resource__memory-title");
    expect(markup).toContain("chat-resource__memory-foot");
  });

  test("a card that cannot open drops the open cue", () => {
    const markup = render(
      createElement(ResourceCard, {
        resource: { ...MEMORY_CARD, resourceId: null, viewerUrl: null },
      }),
    );
    expect(markup).toContain("is-static");
    expect(markup).not.toContain("chat-resource__memory-action");
    expect(markup).not.toContain("chat-resource__memory-foot");
  });
});

describe("readResource excerpt", () => {
  const memory = {
    resource_type: "memory",
    resource_id: 3,
    viewer_url: "/viewer/memory/3",
    title: "Jam recipe",
    mime_type: null,
  };

  test("reads a presented memory's excerpt", () => {
    expect(readResource({ ...memory, excerpt: "Rock sugar." })?.excerpt).toBe(
      "Rock sugar.",
    );
  });

  test("older transcripts have none", () => {
    expect(readResource(memory)?.excerpt).toBeNull();
    expect(
      readResource({ ...memory, resource_type: "file", excerpt: "   " })?.excerpt,
    ).toBeNull();
  });

  test("reads what read_file showed for a file", () => {
    expect(
      readResource({ ...memory, resource_type: "file", excerpt: "# Plum tree" })
        ?.excerpt,
    ).toBe("# Plum tree");
  });
});

describe("previewMode", () => {
  test("prefers a server thumbnail over everything else", () => {
    expect(previewMode("markdown", true, true)).toBe("thumbnail");
    expect(previewMode("spreadsheet", true, false)).toBe("thumbnail");
    expect(previewMode("pdf", true, true)).toBe("pdf");
  });

  test("falls back to read text before a bare type tile", () => {
    expect(previewMode("markdown", false, true)).toBe("text");
    expect(previewMode("spreadsheet", false, true)).toBe("text");
    expect(previewMode("markdown", false, false)).toBe("tile");
  });

  test("keeps the live image and PDF renderers", () => {
    expect(previewMode("image", false, true)).toBe("image");
    expect(previewMode("pdf", false, true)).toBe("pdf");
  });

  test("a card that shows one page paints its text, except a PDF draws the page", () => {
    expect(previewMode("pptx", true, true, false, true)).toBe("page");
    expect(previewMode("docx", false, false, false, true)).toBe("page");
    expect(previewMode("markdown", false, true, true, true)).toBe("page");
    expect(previewMode("pdf", true, true, false, true)).toBe("pdf");
    expect(previewMode("pdf", false, false, false, true)).toBe("pdf");
  });
});

describe("pdfThumbPage", () => {
  test("draws the requested page when the document has it", () => {
    expect(pdfThumbPage(3, 40)).toBe(3);
    expect(pdfThumbPage(40, 40)).toBe(40);
  });

  test("falls back to page 1 without a page or outside the document", () => {
    expect(pdfThumbPage(null, 40)).toBe(1);
    expect(pdfThumbPage(41, 40)).toBe(1);
    expect(pdfThumbPage(0, 40)).toBe(1);
    expect(pdfThumbPage(2.5, 40)).toBe(1);
  });

  test("paints the page-1 thumbnail only under page 1", () => {
    expect(showsFirstPage(null)).toBe(true);
    expect(showsFirstPage(1)).toBe(true);
    expect(showsFirstPage(3)).toBe(false);
  });
});

describe("a presented file card that shows one page", () => {
  const PAGE_CARD: ResourceMeta = {
    ...MEMORY_CARD,
    resourceType: "file",
    resourceId: 42,
    viewerUrl: "/viewer/file/42?page=3",
    title: "Annual report.pdf",
    mimeType: "application/pdf",
    rawFilePath: "/Reports/Annual report.pdf",
    page: 3,
    thumbnail: { version: "abc123", width: 362, height: 512 },
    excerpt: "Revenue grew on page three",
  };

  test("a PDF reserves the thumbnail's box for the page image, not its text", () => {
    const markup = render(
      createElement(ResourceCard, { resource: PAGE_CARD, onOpen: () => undefined }),
    );
    expect(markup).toContain("chat-resource__thumb--framed chat-resource__thumb--pdf");
    expect(markup).toContain("aspect-ratio");
    expect(markup).not.toContain("Revenue grew on page three");
    // The server thumbnail is page 1, so it never stands in for page 3.
    expect(markup).not.toContain("<img");
  });

  test("other kinds keep the page's text", () => {
    const markup = render(
      createElement(ResourceCard, {
        resource: {
          ...PAGE_CARD,
          title: "Deck.pptx",
          mimeType:
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
          rawFilePath: "/Deck.pptx",
        },
        onOpen: () => undefined,
      }),
    );
    expect(markup).toContain("Revenue grew on page three");
  });
});
