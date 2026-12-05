import { useRef, useState } from "react";

import { Button, buttonClassName } from "../../component/Button";
import { ContextMenu, type ContextMenuItem } from "../../component/ContextMenu";
import { Icon, type IconName } from "../../component/Icon";
import { useI18n } from "../../i18n";

interface LibrarySelectionBarProps {
  readonly selectedFileCount: number;
  readonly selectedFolderCount: number;
  readonly visibleCount: number;
  /**
   * A click-made selection floats the bar at the bottom of the canvas so it
   * never pushes the cards down between the two clicks of a double-click.
   */
  readonly floating?: boolean;
  readonly onSelectAll: () => void;
  readonly onClear: () => void;
  readonly onCopySelected: () => void;
  readonly onCutSelected: () => void;
  readonly onMoveSelected: () => void;
  readonly onDeleteSelected: () => void;
  readonly onExit: () => void;
}

/** Shortcut tokens shown in tooltips; they match the workspace key handler. */
const SHORTCUTS = {
  copy: { label: "Ctrl/⌘+C", aria: "Control+C Meta+C" },
  cut: { label: "Ctrl/⌘+X", aria: "Control+X Meta+X" },
  selectAll: { label: "Ctrl/⌘+A", aria: "Control+A Meta+A" },
  clear: { label: "Esc", aria: "Escape" },
} as const;

type Shortcut = (typeof SHORTCUTS)[keyof typeof SHORTCUTS];

interface BarActionProps {
  readonly icon: IconName;
  readonly label: string;
  readonly shortcut?: Shortcut;
  /** Explains why the action is disabled; shown as its tooltip. */
  readonly disabledHint?: string;
  readonly disabled?: boolean;
  readonly danger?: boolean;
  /** Hidden on a narrow bar, where the overflow menu offers it instead. */
  readonly overflow?: boolean;
  /** Icon-only at every width; the label lives in the tooltip. */
  readonly iconOnly?: boolean;
  readonly onClick: () => void;
}

/**
 * One command-bar button: an icon with a short label that collapses to the
 * icon alone on a narrow bar. The tooltip carries the keyboard shortcut. A
 * disabled button ignores the pointer, so its explanation sits on a wrapper.
 */
function BarAction({
  icon,
  label,
  shortcut,
  disabledHint,
  disabled = false,
  danger = false,
  overflow = false,
  iconOnly = false,
  onClick,
}: BarActionProps) {
  const { t } = useI18n();
  const tooltip = shortcut
    ? t("library.selection.withShortcut", { label, shortcut: shortcut.label })
    : label;
  const hint = disabled && disabledHint ? disabledHint : undefined;
  const className = [
    "library-selection-bar__action",
    danger ? "library-selection-bar__action--danger" : null,
    overflow ? "library-selection-bar__action--overflow" : null,
    iconOnly ? "library-selection-bar__action--icon" : null,
  ]
    .filter(Boolean)
    .join(" ");

  const button = (
    <Button
      variant="ghost"
      size="sm"
      className={className}
      onClick={onClick}
      disabled={disabled}
      title={hint ? undefined : tooltip}
      aria-label={hint ? `${label}. ${hint}` : label}
      aria-keyshortcuts={shortcut?.aria}
    >
      <Icon name={icon} size={15} />
      {iconOnly ? null : <span className="library-selection-bar__label">{label}</span>}
    </Button>
  );

  return hint ? (
    <span
      className={
        overflow
          ? "library-selection-bar__hint-wrap library-selection-bar__action--overflow"
          : "library-selection-bar__hint-wrap"
      }
      title={hint}
    >
      {button}
    </span>
  ) : (
    button
  );
}

/**
 * Batch actions for the library, laid out as one thin command row in the
 * style of a desktop file manager: a short status on the left, then Copy,
 * Cut, Move, Delete, Select all, and a close control. On a narrow bar the
 * labels collapse to icons and the less-used Move and Select all go into a
 * "more" menu, so the row never wraps. Copy and Cut put the selection on the
 * in-app clipboard (the touch path to Paste); the Move dialog is file-only, so
 * a folder selection disables it and folders move by drag or Cut and Paste.
 */
export function LibrarySelectionBar({
  selectedFileCount,
  selectedFolderCount,
  visibleCount,
  floating = false,
  onSelectAll,
  onClear,
  onCopySelected,
  onCutSelected,
  onMoveSelected,
  onDeleteSelected,
  onExit,
}: LibrarySelectionBarProps) {
  const { t, formatNumber } = useI18n();
  const moreRef = useRef<HTMLButtonElement>(null);
  const [menuAt, setMenuAt] = useState<{
    readonly x: number;
    readonly y: number;
    readonly trigger: HTMLButtonElement;
  } | null>(null);

  const selectedCount = selectedFileCount + selectedFolderCount;
  const nothingSelected = selectedCount === 0;
  const allSelected = visibleCount > 0 && selectedCount === visibleCount;
  const moveBlockedByFolders = selectedFolderCount > 0;
  const moveDisabled = selectedFileCount === 0 || moveBlockedByFolders;
  const moveHint = moveBlockedByFolders ? t("library.selection.moveFoldersHint") : undefined;

  const parts: string[] = [];
  if (selectedFileCount > 0) {
    parts.push(
      t(
        selectedFileCount === 1
          ? "library.selection.filesOne"
          : "library.selection.filesOther",
        { count: formatNumber(selectedFileCount) },
      ),
    );
  }
  if (selectedFolderCount > 0) {
    parts.push(
      t(
        selectedFolderCount === 1
          ? "library.selection.foldersOne"
          : "library.selection.foldersOther",
        { count: formatNumber(selectedFolderCount) },
      ),
    );
  }

  // Select mode keeps its checkboxes until the person leaves it; a click-made
  // selection simply clears.
  const closeLabel = floating
    ? t("library.selection.clearSelection")
    : t("library.selection.exitSelect");
  const closeShortcut = floating ? SHORTCUTS.clear : undefined;

  const overflowItems: readonly ContextMenuItem[] = [
    {
      id: "move",
      label: t("library.selection.moveSelected"),
      icon: "branch",
      disabled: moveDisabled,
      onSelect: onMoveSelected,
    },
    {
      id: "select-all",
      label: t("library.selection.selectAll"),
      icon: "select-all",
      shortcut: SHORTCUTS.selectAll.label,
      disabled: visibleCount === 0 || allSelected,
      onSelect: onSelectAll,
    },
  ];

  const openMore = () => {
    const trigger = moreRef.current;
    if (trigger) {
      const rect = trigger.getBoundingClientRect();
      // Anchor at the button's right edge; the floating bar opens the menu
      // upwards from its top, the top bar downwards from its bottom.
      setMenuAt({ x: rect.right, y: floating ? rect.top : rect.bottom, trigger });
    }
  };

  return (
    <div
      className={
        floating
          ? "library-selection-bar library-selection-bar--floating"
          : "library-selection-bar reveal"
      }
      role="region"
      aria-label={t("library.selection.aria")}
    >
      <p
        className="library-selection-bar__status"
        role="status"
        aria-live="polite"
        title={t("library.selection.visible", { count: formatNumber(visibleCount) })}
      >
        <Icon name="check" size={14} />
        <strong>
          {t("library.selection.selected", { count: formatNumber(selectedCount) })}
        </strong>
        {parts.length > 0 ? (
          <span className="library-selection-bar__kinds">
            {t("library.selection.breakdown", {
              parts: parts.join(t("library.selection.partSeparator")),
            })}
          </span>
        ) : null}
      </p>
      <div
        className="library-selection-bar__actions"
        role="toolbar"
        aria-label={t("library.selection.actionsAria")}
      >
        <BarAction
          icon="copy"
          label={t("library.selection.copySelected")}
          shortcut={SHORTCUTS.copy}
          disabled={nothingSelected}
          onClick={onCopySelected}
        />
        <BarAction
          icon="scissors"
          label={t("library.selection.cutSelected")}
          shortcut={SHORTCUTS.cut}
          disabled={nothingSelected}
          onClick={onCutSelected}
        />
        <BarAction
          icon="branch"
          label={t("library.selection.moveSelected")}
          disabled={moveDisabled}
          disabledHint={moveHint}
          overflow
          onClick={onMoveSelected}
        />
        <BarAction
          icon="paperBasket"
          label={t("library.selection.deleteSelected")}
          disabled={nothingSelected}
          danger
          onClick={onDeleteSelected}
        />
        <span className="library-selection-bar__divider" aria-hidden="true" />
        <BarAction
          icon="select-all"
          label={t("library.selection.selectAll")}
          shortcut={SHORTCUTS.selectAll}
          disabled={visibleCount === 0 || allSelected}
          overflow
          iconOnly
          onClick={onSelectAll}
        />
        <button
          ref={moreRef}
          type="button"
          className={buttonClassName({
            variant: "ghost",
            size: "sm",
            className:
              "library-selection-bar__action library-selection-bar__action--icon library-selection-bar__more",
          })}
          onClick={openMore}
          title={t("library.selection.more")}
          aria-label={t("library.selection.more")}
          aria-haspopup="menu"
          aria-expanded={menuAt !== null}
        >
          <Icon name="more" size={15} />
        </button>
        <BarAction
          icon="close"
          label={closeLabel}
          shortcut={closeShortcut}
          iconOnly
          onClick={floating ? onClear : onExit}
        />
      </div>
      {menuAt ? (
        <ContextMenu
          x={menuAt.x}
          y={menuAt.y}
          items={overflowItems}
          label={t("library.selection.more")}
          onClose={() => setMenuAt(null)}
          returnFocus={menuAt.trigger}
        />
      ) : null}
    </div>
  );
}
