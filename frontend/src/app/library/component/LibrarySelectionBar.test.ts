// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { I18nProvider } from "../../i18n";
import { selectionBarVisible } from "./LibraryDialogSlots";
import { LibrarySelectionBar } from "./LibrarySelectionBar";

const noop = () => undefined;

// Bun's `navigator` has no language list; pin English so the provider renders
// the English source strings.
if (typeof navigator !== "undefined" && navigator.language === undefined) {
  Object.defineProperty(navigator, "language", { value: "en", configurable: true });
}

function renderBar(
  files: number,
  folders: number,
  options: { visible?: number; selecting?: boolean; system?: number } = {},
): string {
  return renderToStaticMarkup(
    createElement(
      I18nProvider,
      null,
      createElement(LibrarySelectionBar, {
        selectedFileCount: files,
        selectedFolderCount: folders,
        visibleCount: options.visible ?? 7,
        selecting: options.selecting ?? false,
        selectedSystemFolderCount: options.system ?? 0,
        onSelectAll: noop,
        onClear: noop,
        onCopySelected: noop,
        onCutSelected: noop,
        onMoveSelected: noop,
        onDeleteSelected: noop,
        onExit: noop,
      }),
    ),
  );
}

function buttonFor(markup: string, label: string): string {
  const match = (markup.match(/<button[^>]*>/g) ?? []).find((tag: string) =>
    tag.includes(`aria-label="${label}`),
  );
  if (!match) {
    throw new Error(`no button labelled ${label}`);
  }
  return match;
}

describe("LibrarySelectionBar", () => {
  test("shows the count only, with no files or folders breakdown", () => {
    const markup = renderBar(0, 2);
    expect(markup).toContain("2 items selected");
    expect(markup).not.toContain("folders)");
    expect(markup).not.toContain("0 files");
    expect(markup).toContain('title="7 visible in this folder"');
    expect(renderBar(1, 3)).toContain("4 items selected");
    expect(renderBar(1, 0)).toContain("1 item selected");
  });

  test("has a single, top placement", () => {
    const markup = renderBar(1, 0);
    expect(markup).not.toContain("floating");
    expect(markup).toContain('class="library-selection-bar"');
  });

  test("has no explanatory paragraph or Done button", () => {
    const markup = renderBar(0, 2);
    expect(markup).not.toContain("Move selected works on files only");
    expect(markup).not.toContain(">Done<");
  });

  test("puts keyboard shortcuts in tooltips", () => {
    const markup = renderBar(2, 0);
    expect(buttonFor(markup, "Copy")).toContain('title="Copy (Ctrl/⌘+C)"');
    expect(buttonFor(markup, "Cut")).toContain('title="Cut (Ctrl/⌘+X)"');
    expect(buttonFor(markup, "Select all")).toContain('title="Select all (Ctrl/⌘+A)"');
    expect(buttonFor(markup, "Clear selection")).toContain(
      'title="Clear selection (Esc)"',
    );
    // The Delete key is not wired, so "Move to paper basket" claims no shortcut.
    expect(buttonFor(markup, "Move to paper basket")).toContain('title="Move to paper basket"');
  });

  test("disables Move with an explanation when folders are selected", () => {
    const markup = renderBar(1, 1);
    const move = buttonFor(markup, "Move");
    expect(move).toContain("disabled");
    expect(move).toContain("Folders move by drag, or by Cut and Paste.");
    expect(markup).toContain('title="Folders move by drag, or by Cut and Paste."');
  });

  test("disables Cut, Move and trash with the lock hint for a system folder", () => {
    const hint = "System folder: it can&#x27;t be renamed, moved, or deleted";
    const markup = renderBar(0, 1, { system: 1 });
    for (const label of ["Cut", "Move", "Move to paper basket"]) {
      const button = buttonFor(markup, label);
      expect(button).toContain("disabled");
      expect(button).toContain(hint);
    }
    expect(buttonFor(markup, "Copy")).not.toContain("disabled");
  });

  test("enables Move for a file-only selection", () => {
    expect(buttonFor(renderBar(2, 0), "Move")).not.toContain("disabled");
  });

  test("leaves Select mode from the close control", () => {
    const markup = renderBar(1, 0, { selecting: true });
    expect(markup).toContain('aria-label="Done selecting"');
    expect(markup).not.toContain('aria-label="Clear selection"');
  });

  test("offers an overflow menu for narrow bars", () => {
    const more = buttonFor(renderBar(1, 0), "More actions");
    expect(more).toContain('aria-haspopup="menu"');
    expect(more).toContain('aria-expanded="false"');
  });
});

describe("selectionBarVisible", () => {
  test("shows in Select mode or while anything is selected", () => {
    expect(selectionBarVisible(true, 0, 0)).toBe(true);
    expect(selectionBarVisible(false, 1, 0)).toBe(true);
    expect(selectionBarVisible(false, 0, 2)).toBe(true);
    expect(selectionBarVisible(false, 0, 0)).toBe(false);
  });
});
