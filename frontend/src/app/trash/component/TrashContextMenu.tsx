import { ContextMenu, type ContextMenuItem } from "../../component/ContextMenu";
import { useI18n } from "../../i18n";
import type { TrashTableRow } from "../table-rows";

export interface TrashMenuTarget {
  readonly x: number;
  readonly y: number;
  /** The rows the action applies to: the whole selection, or the one row. */
  readonly rows: readonly TrashTableRow[];
  readonly returnFocus: HTMLElement | null;
}

/**
 * The menu behind right-click, the "⋯" button, Shift+F10, and a long press.
 * Restore and Delete forever act on every row it was opened for; Properties
 * needs exactly one. A match inside a deleted folder can only be opened.
 */
export function TrashContextMenu({
  target,
  searching,
  onClose,
  onRestore,
  onDeleteForever,
  onProperties,
  onShowInTable,
  onOpenInside,
}: {
  readonly target: TrashMenuTarget;
  readonly searching: boolean;
  readonly onClose: () => void;
  readonly onRestore: (rows: readonly TrashTableRow[]) => void;
  readonly onDeleteForever: (rows: readonly TrashTableRow[]) => void;
  readonly onProperties: (row: TrashTableRow) => void;
  readonly onShowInTable: (row: TrashTableRow) => void;
  readonly onOpenInside: (row: TrashTableRow) => void;
}) {
  const { t, formatNumber } = useI18n();
  const { rows } = target;
  const single = rows.length === 1 ? rows[0] : null;
  const items: ContextMenuItem[] = [];

  if (single?.inside) {
    items.push({
      id: "open-inside",
      label: t("trash.menu.openInside"),
      icon: "folder",
      onSelect: () => onOpenInside(single),
    });
  } else {
    items.push(
      {
        id: "restore",
        label: single ? t("trash.menu.restore") : t("trash.menu.restoreSelected"),
        icon: "history",
        onSelect: () => onRestore(rows),
      },
      {
        id: "delete-forever",
        label: t("trash.menu.deleteForever"),
        icon: "trash",
        shortcut: "Del",
        danger: true,
        onSelect: () => onDeleteForever(rows),
      },
      {
        id: "properties",
        label: t("trash.menu.properties"),
        icon: "info",
        disabled: single === null,
        onSelect: () => {
          if (single) {
            onProperties(single);
          }
        },
      },
    );
    if (single && searching) {
      items.push({
        id: "show-in-table",
        label: t("trash.menu.showInTable"),
        icon: "arrow-up-right",
        onSelect: () => onShowInTable(single),
      });
    }
  }

  return (
    <ContextMenu
      x={target.x}
      y={target.y}
      items={items}
      label={
        single
          ? t("trash.row.menuLabel", { name: single.name })
          : t("trash.menu.label", { count: formatNumber(rows.length) })
      }
      onClose={onClose}
      returnFocus={target.returnFocus}
    />
  );
}
