// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
import { createElement, type ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { I18nProvider } from "../../i18n";
import { LIBRARY_TABS, libraryTabId } from "./LibraryTabStrip";
import { LibrarySharedToolbar, LibraryToolbar } from "./LibraryToolbar";

const noop = () => undefined;

// Bun's `navigator` has no language list; pin English so the provider renders
// the English source strings.
if (typeof navigator !== "undefined" && navigator.language === undefined) {
  Object.defineProperty(navigator, "language", { value: "en", configurable: true });
}

function render(element: ReactElement): string {
  return renderToStaticMarkup(createElement(I18nProvider, null, element));
}

function filesHeader(path = "/"): string {
  return render(
    createElement(LibraryToolbar, {
      path,
      rawQuery: "",
      activeQuery: "",
      sort: "modified",
      view: "board",
      selecting: false,
      folderCount: 2,
      fileCount: 3,
      loading: false,
      settling: false,
      onNavigate: noop,
      onQueryChange: noop,
      onQuerySubmit: noop,
      onClearQuery: noop,
      onSortChange: noop,
      onOpenShared: noop,
      onViewChange: noop,
      onToggleSelecting: noop,
      onUpload: noop,
      onNewFolder: noop,
      onDeleteFolder: noop,
      onNewMarkdown: noop,
    }),
  );
}

function sharedHeader(): string {
  return render(
    createElement(LibrarySharedToolbar, {
      lead: createElement("nav", { className: "library-crumbs" }),
      folderCount: 1,
      fileCount: 1,
      loading: false,
      onOpenFiles: noop,
      onOpenSharedIndex: noop,
    }),
  );
}

/**
 * The header's element skeleton: tag names and classes in document order,
 * ignoring the breadcrumb contents and which tab or view is active.
 */
function skeleton(html: string): string[] {
  const leadStart = html.indexOf('<div class="library-topbar__lead">');
  const toolsStart = html.indexOf('<div class="library-topbar__tools">');
  const withoutLead = html.slice(0, leadStart) + html.slice(toolsStart);
  return withoutLead.split("<").flatMap((chunk) => {
    const tag = /^[a-z]+/.exec(chunk)?.[0];
    const attributes = chunk.slice(0, chunk.indexOf(">"));
    const start = attributes.indexOf('class="');
    if (!tag || start < 0) {
      return [];
    }
    const value = attributes.slice(start + 7, attributes.indexOf('"', start + 7));
    return [`${tag}.${value.replace(" is-active", "")}`];
  });
}

function tabIds(html: string): string[] {
  return [...html.matchAll(/role="tab" id="([^"]+)"/g)].map((match) => match[1]);
}

describe("Library header", () => {
  test("the Library has Files and Shared with me tabs and no Memories tab", () => {
    expect(LIBRARY_TABS.map((tab) => tab.collection)).toEqual(["files", "shared"]);
    for (const html of [filesHeader(), sharedHeader()]) {
      expect(tabIds(html)).toEqual([libraryTabId("files"), libraryTabId("shared")]);
      expect(html).not.toContain("library-tab-memories");
    }
  });

  test("every tab renders the full two-row header", () => {
    for (const html of [filesHeader(), sharedHeader()]) {
      expect(html).toContain('class="library-topbar"');
      expect(html).toContain("library-topbar__row");
      expect(html).toContain("library-topbar__lead");
      expect(html).toContain("library-topbar__tools");
      expect(html).toContain("library-viewstrip");
      expect(html).toContain("library-viewstrip__meta");
      expect(html).toContain("library-viewstrip__controls");
    }
  });

  test("Shared with me keeps the Files header skeleton, so switching tabs cannot jump", () => {
    expect(skeleton(filesHeader()).length).toBeGreaterThan(15);
    expect(skeleton(sharedHeader())).toEqual(skeleton(filesHeader()));
  });

  test("the active tab is marked on each header", () => {
    expect(filesHeader()).toMatch(/id="library-tab-files" aria-selected="true"/);
    expect(sharedHeader()).toMatch(/id="library-tab-shared" aria-selected="true"/);
    expect(sharedHeader()).toMatch(/id="library-tab-files" aria-selected="false"/);
  });

  test("Shared with me disables the write and view controls instead of removing them", () => {
    const html = sharedHeader();
    expect(html).toMatch(/<input[^>]*type="search"[^>]*disabled=""/);
    expect(html).toMatch(/<select[^>]*disabled=""/);
    // Upload, New note, New folder, Board, List, and Select stay in place, disabled.
    expect(html.match(/<button[^>]*disabled=""/g)?.length).toBe(6);
    expect(html).not.toContain("btn--danger");
  });

  test("Files keeps its controls enabled", () => {
    const html = filesHeader();
    expect(html).not.toMatch(/<input[^>]*type="search"[^>]*disabled=""/);
    expect(html).not.toMatch(/<select[^>]*disabled=""/);
    expect(html).not.toMatch(/<button[^>]*disabled=""/);
  });
});

describe("LibraryToolbar selection bar", () => {
  test("replaces the lead and tools row while a selection bar is given", () => {
    const withBar = render(
      createElement(LibraryToolbar, {
        path: "/",
        rawQuery: "",
        activeQuery: "",
        sort: "modified",
        view: "board",
        selecting: false,
        folderCount: 2,
        fileCount: 3,
        loading: false,
        settling: false,
        onNavigate: noop,
        onQueryChange: noop,
        onQuerySubmit: noop,
        onClearQuery: noop,
        onSortChange: noop,
        onOpenShared: noop,
        onViewChange: noop,
        onToggleSelecting: noop,
        onUpload: noop,
        onNewFolder: noop,
        onDeleteFolder: noop,
        onNewMarkdown: noop,
        selectionBar: createElement("div", { className: "library-selection-bar" }),
      }),
    );
    expect(withBar).toContain("library-topbar__row--selection");
    expect(withBar).toContain("library-selection-bar");
    expect(withBar).not.toContain("library-topbar__tools");
    expect(withBar).not.toContain("library-sort");
    expect(filesHeader()).not.toContain("library-topbar__row--selection");
  });
});
