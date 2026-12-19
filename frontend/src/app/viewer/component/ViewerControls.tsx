import type { ReactNode } from "react";
import { createPortal } from "react-dom";

import { useI18n } from "../../i18n";
import { useViewerToolbarSlot } from "./viewer-toolbar-slot";

interface ViewerControlsProps {
  /** The viewer's own bar class; it keeps its inline look without a header. */
  readonly className: string;
  /** Keep the bar inline even inside a dialog (fullscreen PDF covers the header). */
  readonly inline?: boolean;
  readonly children: ReactNode;
}

/**
 * A viewer's control bar. Inside a preview dialog it is portaled into the
 * dialog's header row (`viewer-controls--header`), so the document never gets
 * a separate bar of its own; elsewhere it renders in place. React events from
 * the portaled controls still bubble through the viewer's component tree.
 */
export function ViewerControls({ className, inline = false, children }: ViewerControlsProps) {
  const { t } = useI18n();
  const slot = useViewerToolbarSlot();
  const inHeader = slot !== null && !inline;
  const bar = (
    <div
      className={inHeader ? `${className} viewer-controls--header` : className}
      role="group"
      aria-label={t("library.viewer.controls")}
    >
      {children}
    </div>
  );
  return inHeader ? createPortal(bar, slot.element) : bar;
}
