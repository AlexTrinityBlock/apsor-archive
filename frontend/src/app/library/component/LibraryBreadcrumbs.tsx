import { useState, type DragEvent } from "react";

import { pathSegments } from "../../../lib/format";
import { Breadcrumbs, type BreadcrumbItem } from "../../component/Breadcrumbs";
import { systemRootLabel } from "../../component/system-folder";
import { useI18n } from "../../i18n";
import {
  canDropAny,
  currentLibraryDrag,
  droppedItems,
  endLibraryDrag,
  resolveDragKind,
  type LibraryItemRef,
} from "./library-drag";
import type { FileOperationMode } from "./library-utils";

interface LibraryBreadcrumbsProps {
  readonly path: string;
  readonly onNavigate: (path: string) => void;
  /**
   * When set, every ancestor crumb accepts dragged Library items, so a card
   * can be moved (Alt: copied) up the tree without leaving the folder.
   */
  readonly onDropItems?: (
    items: readonly LibraryItemRef[],
    targetFolder: string,
    mode: FileOperationMode,
  ) => void;
}

interface CrumbDrop {
  readonly path: string;
  readonly allowed: boolean;
}

/**
 * The compact archive-path trail. Every folder segment is a button that
 * navigates to that folder's REST route; the current leaf stays a quiet marker.
 */
export function LibraryBreadcrumbs({ path, onNavigate, onDropItems }: LibraryBreadcrumbsProps) {
  const { t } = useI18n();
  const segments = pathSegments(path);
  const [drop, setDrop] = useState<CrumbDrop | null>(null);

  const dropProps = (target: string) => {
    if (!onDropItems) {
      return {};
    }
    return {
      onDragOver: (event: DragEvent<HTMLButtonElement>) => {
        if (resolveDragKind(event) !== "items") {
          return;
        }
        event.preventDefault();
        const items = currentLibraryDrag();
        const allowed = items !== null && canDropAny(items, target);
        if (allowed) {
          event.dataTransfer.dropEffect = event.altKey ? "copy" : "move";
        } else {
          event.dataTransfer.dropEffect = "none";
        }
        setDrop({ path: target, allowed });
      },
      onDragLeave: () => {
        setDrop((current) => (current?.path === target ? null : current));
      },
      onDrop: (event: DragEvent<HTMLButtonElement>) => {
        const items = droppedItems(event);
        setDrop(null);
        if (items === null) {
          return;
        }
        event.preventDefault();
        const copy = event.altKey;
        endLibraryDrag();
        if (canDropAny(items, target)) {
          onDropItems(items, target, copy ? "copy" : "move");
        }
      },
    };
  };

  const dropClass = (target: string): string | undefined => {
    if (drop?.path !== target) {
      return undefined;
    }
    return drop.allowed ? "is-drop-target" : "is-drop-blocked";
  };

  const items: BreadcrumbItem[] = [
    {
      key: "/",
      label: t("library.breadcrumbs.root"),
      icon: "library",
      onSelect: () => onNavigate("/"),
      className: dropClass("/"),
      buttonProps: segments.length > 0 ? dropProps("/") : undefined,
    },
    ...segments.map((segment, index): BreadcrumbItem => {
      const target = `/${segments.slice(0, index + 1).join("/")}`;
      const label = systemRootLabel(target, t) ?? segment;
      if (index === segments.length - 1) {
        return { key: target, label };
      }
      return {
        key: target,
        label,
        onSelect: () => onNavigate(target),
        className: dropClass(target),
        buttonProps: dropProps(target),
      };
    }),
  ];

  return <Breadcrumbs label={t("library.breadcrumbs.aria")} items={items} />;
}
