import { createContext, useContext } from "react";

/** A preview dialog's header slot for a viewer's own controls. */
export interface ViewerToolbarSlot {
  /** The empty header element the viewer portals its controls into. */
  readonly element: HTMLElement;
  /**
   * The dialog already offers Download in its header, so the viewer drops its
   * own download link instead of showing a second one.
   */
  readonly offersDownload: boolean;
}

/**
 * Where a viewer draws its controls (page status, zoom, wrap, sheet tabs...).
 *
 * A preview dialog renders an empty element in its header and provides it
 * here; every viewer bar goes through `ViewerControls`, which portals into that
 * element instead of stacking another bar above the document. `null` means no
 * dialog header is available (the agent inspector), and the viewer keeps its
 * inline bar.
 */
export const ViewerToolbarSlotContext = createContext<ViewerToolbarSlot | null>(null);

/** The header slot a viewer may portal its controls into, or `null`. */
export function useViewerToolbarSlot(): ViewerToolbarSlot | null {
  return useContext(ViewerToolbarSlotContext);
}
