// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
// @ts-expect-error -- Node built-ins are provided by the Bun runtime; the frontend tsconfig does not load @types/node.
import { readdirSync, readFileSync, statSync } from "node:fs";
// @ts-expect-error -- Node built-ins are provided by the Bun runtime; the frontend tsconfig does not load @types/node.
import { join } from "node:path";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import { I18nProvider } from "../i18n";
import { SandboxedFrame } from "../viewer/component/SandboxedFrame";
import { buildSandboxedSrcdoc, FRAME_SANDBOX } from "../viewer/component/sandboxed-frame";
import { ResourceCard } from "./component/ResourceCard";
import {
  cappedFrameHeight,
  FrameSlots,
  fitsInline,
  INLINE_FRAME_MAX_BYTES,
  inlineFrameKind,
} from "./inline-frame";
import type { ResourceMeta } from "./types";

const CHAT_DIR = new URL(".", import.meta.url).pathname;

const HTML_CARD: ResourceMeta = {
  resourceType: "file",
  resourceId: 42,
  viewerUrl: "/viewer/file/42",
  title: "chart.html",
  mimeType: "text/html",
  rawFilePath: "/notes/chart.html",
  chunk: 1,
  page: null,
  thumbnail: null,
  excerpt: null,
  previewText: "<h1>Hello</h1>",
  previewTextTruncated: false,
  livePreview: true,
  previewTable: null,
  version: 3,
  sizeBytes: 1200,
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
          createElement(MemoryRouter, null, element),
        ),
      ),
    );
  } finally {
    pin(original);
  }
}

function sourceFiles(directory: string): string[] {
  return (readdirSync(directory) as string[]).flatMap((entry: string) => {
    const path = join(directory, entry);
    if (statSync(path).isDirectory()) {
      return sourceFiles(path);
    }
    return /\.tsx?$/.test(entry) && !/\.test\.tsx?$/.test(entry) ? [path] : [];
  });
}

describe("inlineFrameKind", () => {
  test("renders HTML and SVG file cards", () => {
    expect(inlineFrameKind(HTML_CARD, "html")).toBe("html");
    expect(inlineFrameKind(HTML_CARD, "svg")).toBe("svg");
    // An older card without a size still renders; the text is checked later.
    expect(inlineFrameKind({ ...HTML_CARD, sizeBytes: null }, "html")).toBe("html");
  });

  test("keeps the ordinary card for other kinds, memories, pages, and large files", () => {
    expect(inlineFrameKind(HTML_CARD, "markdown")).toBeNull();
    expect(inlineFrameKind(HTML_CARD, "image")).toBeNull();
    expect(inlineFrameKind(HTML_CARD, null)).toBeNull();
    expect(inlineFrameKind({ ...HTML_CARD, resourceType: "memory" }, "html")).toBeNull();
    expect(inlineFrameKind({ ...HTML_CARD, resourceId: null }, "html")).toBeNull();
    expect(inlineFrameKind({ ...HTML_CARD, page: 2 }, "html")).toBeNull();
    expect(
      inlineFrameKind({ ...HTML_CARD, sizeBytes: INLINE_FRAME_MAX_BYTES + 1 }, "html"),
    ).toBeNull();
  });

  test("checks fetched text against the same limit", () => {
    expect(fitsInline("<p>ok</p>")).toBe(true);
    expect(fitsInline("x".repeat(INLINE_FRAME_MAX_BYTES + 1))).toBe(false);
  });
});

describe("cappedFrameHeight", () => {
  test("clips a tall page at the cap and leaves a short one whole", () => {
    expect(cappedFrameHeight(300, 480)).toEqual({ visible: 300, clipped: false });
    expect(cappedFrameHeight(480, 480)).toEqual({ visible: 480, clipped: false });
    expect(cappedFrameHeight(1800, 480)).toEqual({ visible: 480, clipped: true });
  });
});

describe("FrameSlots", () => {
  test("holds at most the limit and evicts the oldest holder", () => {
    const slots = new FrameSlots(2);
    let changes = 0;
    const stop = slots.subscribe(() => {
      changes += 1;
    });
    expect(slots.acquire("a")).toBeNull();
    expect(slots.acquire("b")).toBeNull();
    expect(slots.acquire("a")).toBeNull();
    expect(slots.acquire("c")).toBe("a");
    expect(slots.has("a")).toBe(false);
    expect(slots.has("b") && slots.has("c")).toBe(true);
    expect(slots.size()).toBe(2);
    expect(slots.isFull()).toBe(true);
    slots.release("b");
    expect(slots.isFull()).toBe(false);
    slots.release("missing");
    expect(slots.size()).toBe(1);
    expect(changes).toBe(4);
    stop();
    slots.acquire("d");
    expect(changes).toBe(4);
  });
});

describe("the chat frame is the viewer's sandboxed frame", () => {
  test("renders exactly sandbox=allow-scripts with the buildSandboxedSrcdoc document", () => {
    const content = '<script>document.title="x"</script><h1>Hi</h1>';
    const markup = render(
      createElement(SandboxedFrame, {
        content,
        kind: "html",
        fileName: "chart.html",
        className: "chat-frame__frame",
        initialHeight: 240,
      }),
    );
    expect(FRAME_SANDBOX).toBe("allow-scripts");
    const sandboxes = [...markup.matchAll(/sandbox="([^"]*)"/g)].map((match) => match[1]);
    expect(sandboxes).toEqual(["allow-scripts"]);
    expect(markup).not.toContain("allow-same-origin");
    expect(markup).not.toMatch(/\ssrc="/);
    const srcdoc = /srcDoc="([^"]*)"/i.exec(markup)?.[1] ?? "";
    const decoded = srcdoc
      .replace(/&lt;/g, "<")
      .replace(/&gt;/g, ">")
      .replace(/&quot;/g, '"')
      .replace(/&#x27;/g, "'")
      .replace(/&amp;/g, "&");
    expect(decoded).toBe(buildSandboxedSrcdoc(content, "html"));
    expect(markup).toContain('class="chat-frame__frame"');
  });

  test("the inline preview renders only through SandboxedFrame", () => {
    const source = readFileSync(join(CHAT_DIR, "component/InlineFramePreview.tsx"), "utf8");
    expect(source).toContain('from "../../viewer/component/SandboxedFrame"');
    expect(source).toContain("<SandboxedFrame");
  });

  test("no chat module builds its own frame, sandbox, or srcdoc", () => {
    for (const file of sourceFiles(CHAT_DIR)) {
      const source = readFileSync(file, "utf8");
      expect({ file, iframe: /<iframe/i.test(source) }).toEqual({ file, iframe: false });
      expect({ file, srcdoc: /srcDoc\s*=/.test(source) }).toEqual({ file, srcdoc: false });
      expect({ file, sandbox: /\bsandbox\s*=/.test(source) }).toEqual({ file, sandbox: false });
      expect({ file, same: source.includes("allow-same-origin") }).toEqual({
        file,
        same: false,
      });
    }
  });
});

describe("the framed resource card", () => {
  test("is a group with the open control beside the preview, never around it", () => {
    const markup = render(
      createElement(ResourceCard, { resource: HTML_CARD, onOpen: () => undefined }),
    );
    expect(markup).toContain('role="group"');
    expect(markup).toContain("chat-resource--framed");
    expect(markup).toContain("chat-frame");
    expect(markup).toContain("Version 3");
    // The preview area comes before, and outside, the only card button.
    const preview = markup.indexOf("chat-resource__preview--frame");
    const open = markup.indexOf('class="chat-resource__open"');
    expect(preview).toBeGreaterThan(-1);
    expect(open).toBeGreaterThan(preview);
    expect(markup.slice(0, preview)).not.toContain("<button");
    expect(markup.slice(0, open)).not.toContain("<a ");
  });

  test("other file cards keep the whole-card button", () => {
    const markup = render(
      createElement(ResourceCard, {
        resource: { ...HTML_CARD, title: "notes.md", mimeType: "text/markdown" },
        onOpen: () => undefined,
      }),
    );
    expect(markup).not.toContain("chat-resource--framed");
    expect(markup).toMatch(/^<div class="chat-resource-row"><button/);
  });
});
