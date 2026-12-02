import type { CutMarkers } from "./library-clipboard";
import type { LibraryItemRef } from "./library-drag";
import type { SelectionKey, SelectionModifiers } from "./library-selection";
import type { FileOperationMode } from "./library-utils";

/** Selection, cut, and drag wiring shared by the board and the list view. */
export interface LibraryItemInteractionProps {
  /** The explicit Select mode, which shows checkboxes. */
  readonly selecting: boolean;
  readonly selectedKeys: ReadonlySet<SelectionKey>;
  readonly cutMarkers: CutMarkers;
  readonly onToggleItem: (key: SelectionKey) => void;
  readonly onSelectItem: (key: SelectionKey, modifiers: SelectionModifiers) => void;
  /** The items a drag that starts on `origin` carries. */
  readonly dragItemsFor: (origin: LibraryItemRef) => readonly LibraryItemRef[];
  readonly onDropItems: (
    items: readonly LibraryItemRef[],
    targetFolder: string,
    mode: FileOperationMode,
  ) => void;
}
