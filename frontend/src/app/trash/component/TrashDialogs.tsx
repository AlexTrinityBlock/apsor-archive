import type { TrashTableRow } from "../table-rows";
import { DeleteForeverDialog } from "./DeleteForeverDialog";
import { DeleteForeverSelectedDialog } from "./DeleteForeverSelectedDialog";
import { TrashPropertiesDialog } from "./TrashPropertiesDialog";

/** The Properties dialog and the Delete forever confirmation (one entry or many). */
export function TrashDialogs({
  properties,
  erasing,
  onCloseProperties,
  onCloseErasing,
}: {
  readonly properties: TrashTableRow | null;
  readonly erasing: readonly TrashTableRow[] | null;
  readonly onCloseProperties: () => void;
  readonly onCloseErasing: () => void;
}) {
  return (
    <>
      {properties ? <TrashPropertiesDialog row={properties} onClose={onCloseProperties} /> : null}
      {erasing && erasing.length === 1 ? (
        <DeleteForeverDialog
          entry={erasing[0].entry}
          onClose={onCloseErasing}
          onDeleted={onCloseErasing}
        />
      ) : null}
      {erasing && erasing.length > 1 ? (
        <DeleteForeverSelectedDialog
          entries={erasing.map((row) => row.entry)}
          onClose={onCloseErasing}
        />
      ) : null}
    </>
  );
}
