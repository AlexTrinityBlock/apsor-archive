// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { afterEach, describe, expect, test } from "bun:test";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { memoryReference } from "../../lib/memory-reference";
import { I18nProvider } from "../i18n";
import {
  COPY_ICON_SIZE,
  CopyButton,
  isolateCopyClick,
  isolateCopyKey,
  selectNodeText,
  writeClipboard,
} from "./CopyButton";
import { MemoryReferenceCopy } from "./memory/MemoryReferenceCopy";
import { ToastProvider } from "./Toast";

type Globals = Record<string, unknown>;
const globals = globalThis as unknown as Globals;
const saved = {
  navigator: globals.navigator,
  window: globals.window,
  document: globals.document,
};

afterEach(() => {
  for (const [key, value] of Object.entries(saved)) {
    if (value === undefined) {
      delete globals[key];
    } else {
      setGlobal(key, value);
    }
  }
});

function setGlobal(key: string, value: unknown): void {
  Object.defineProperty(globalThis, key, {
    value,
    configurable: true,
    writable: true,
  });
}

/** A minimal document whose `execCommand("copy")` returns `result`. */
function fakeDocument(result: boolean) {
  const state = {
    appended: 0,
    removed: 0,
    commands: [] as string[],
    ranges: [] as [number, number][],
  };
  const area = {
    value: "",
    style: {} as Record<string, string>,
    setAttribute: () => undefined,
    select: () => undefined,
    setSelectionRange: (start: number, end: number) => {
      state.ranges.push([start, end]);
    },
    remove: () => {
      state.removed += 1;
    },
  };
  setGlobal("document", {
    createElement: () => area,
    body: {
      appendChild: () => {
        state.appended += 1;
      },
    },
    execCommand: (command: string) => {
      state.commands.push(command);
      return result;
    },
  });
  return { state, area };
}

/** Renders inside the app providers with a fixed English browser locale. */
function render(node: ReactNode): string {
  // Bun's navigator reports no language, so pin one for locale detection.
  setGlobal("navigator", { language: "en", languages: ["en"] });
  return renderToStaticMarkup(
    createElement(I18nProvider, null, createElement(ToastProvider, null, node)),
  );
}

describe("writeClipboard", () => {
  test("uses the async Clipboard API in a secure context", async () => {
    const written: string[] = [];
    setGlobal("navigator", {
      clipboard: {
        writeText: (value: string) => {
          written.push(value);
          return Promise.resolve();
        },
      },
    });
    setGlobal("window", { isSecureContext: true });
    await writeClipboard("[memory:7]");
    expect(written).toEqual(["[memory:7]"]);
  });

  test("falls back to execCommand when the Clipboard API rejects", async () => {
    setGlobal("navigator", {
      clipboard: { writeText: () => Promise.reject(new Error("denied")) },
    });
    setGlobal("window", { isSecureContext: true });
    const { state, area } = fakeDocument(true);
    await writeClipboard("hello");
    expect(area.value).toBe("hello");
    expect(state.commands).toEqual(["copy"]);
    expect(state.appended).toBe(1);
    expect(state.removed).toBe(1);
  });

  test("falls back when the Clipboard API is missing and copies the whole text", async () => {
    setGlobal("navigator", {});
    setGlobal("window", { isSecureContext: true });
    const { state, area } = fakeDocument(true);
    const long = "x".repeat(250_000);
    await writeClipboard(long);
    // The fallback carries every character and selects the full range (iOS).
    expect(area.value).toHaveLength(250_000);
    expect(state.ranges).toEqual([[0, 250_000]]);
    expect(area.style.fontSize).toBe("16px");
    expect(state.removed).toBe(1);
  });

  test("falls back outside a secure context and rejects when copy fails", async () => {
    setGlobal("navigator", {});
    setGlobal("window", { isSecureContext: false });
    const { state } = fakeDocument(false);
    await expect(writeClipboard("hello")).rejects.toThrow();
    // The helper textarea never lingers, even on failure.
    expect(state.removed).toBe(1);
  });
});

describe("selectNodeText", () => {
  test("selects the whole node for a manual copy", () => {
    const calls: unknown[] = [];
    const node = { nodeName: "PRE" } as unknown as Node;
    const selected = selectNodeText(node, {
      removeAllRanges: () => calls.push("clear"),
      selectAllChildren: (target: Node) => calls.push(target),
    });
    expect(selected).toBe(true);
    expect(calls).toEqual(["clear", node]);
  });

  test("does nothing without a node or a selection", () => {
    const selection = {
      removeAllRanges: () => {
        throw new Error("unexpected");
      },
      selectAllChildren: () => {
        throw new Error("unexpected");
      },
    };
    expect(selectNodeText(null, selection)).toBe(false);
    expect(selectNodeText({} as Node, null)).toBe(false);
  });
});

describe("copy event isolation", () => {
  test("a click never reaches the card it sits on", () => {
    const calls: string[] = [];
    isolateCopyClick({
      stopPropagation: () => calls.push("stop"),
      preventDefault: () => calls.push("prevent"),
    });
    expect(calls).toEqual(["stop", "prevent"]);
  });

  test("Enter and Space stay on the button; Escape and Tab propagate", () => {
    const stopped: string[] = [];
    for (const key of ["Enter", " ", "Escape", "Tab"]) {
      isolateCopyKey({ key, stopPropagation: () => stopped.push(key) });
    }
    expect(stopped).toEqual(["Enter", " "]);
  });
});

describe("CopyButton", () => {
  test("renders the shared copy icon, label, and tooltip", () => {
    const html = render(createElement(CopyButton, { value: "text", label: "Copy text" }));
    expect(html).toContain('class="copy-button"');
    expect(html).toContain('aria-label="Copy text"');
    expect(html).toContain('title="Copy text"');
    expect(html).toContain(`width="${COPY_ICON_SIZE}"`);
    expect(html).toContain('type="button"');
  });

  test("an icon-only button keeps a polite live region for the Copied state", () => {
    const html = render(createElement(CopyButton, { value: "text", iconOnly: true }));
    expect(html).toContain("is-icon-only");
    expect(html).toContain('aria-live="polite"');
    expect(html).toContain('aria-label="Copy"');
  });

  test("an empty value disables the button", () => {
    const html = render(createElement(CopyButton, { value: "" }));
    expect(html).toContain("disabled");
  });
});

describe("memory reference", () => {
  test("is the [memory:id] label the agent cites and accepts", () => {
    expect(memoryReference(42)).toBe("[memory:42]");
  });

  test("the memory copy control uses the shared button and names the reference", () => {
    const html = render(createElement(MemoryReferenceCopy, { memoryId: 42 }));
    expect(html).toContain("copy-button is-icon-only memory-ref-copy");
    expect(html).toContain('aria-label="Copy memory reference"');
    expect(html).toContain("[memory:42]");
  });
});
