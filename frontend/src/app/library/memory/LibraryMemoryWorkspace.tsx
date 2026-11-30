import type { LibraryMemoryRoute } from "../../../lib/library-url";
import { useI18n } from "../../i18n";
import { MemoryMissing } from "./component/MemoryMissing";
import { MemoryReadView } from "./component/MemoryReadView";
import { parseMemoryId } from "./component/helpers";
import "./memory.css";

/** The one memory route that renders: the reader. */
export type LibraryMemoryReadableRoute = Extract<
  LibraryMemoryRoute,
  { readonly kind: "read" }
>;

/**
 * The memory reader at `/library/memories/:id`: one record with its related
 * memories and history. It is the target of every memory citation. Memories
 * are browsed on the Timeline, so this is not a Library tab and carries no
 * tab strip; `LibraryPage` redirects the retired `/library/memories` index
 * and `/library/memories/new` page to the Timeline. The Library page is
 * fixed-height, so the memory canvas owns its own scroll.
 */
export function LibraryMemoryWorkspace({
  route,
}: {
  readonly route: LibraryMemoryReadableRoute;
}) {
  const { t } = useI18n();
  const parsedId = parseMemoryId(route.rawId);

  return (
    <div className="library-page library-page--memories">
      <h1 className="visually-hidden">{t("library.page.title")}</h1>
      <div className="library-canvas library-canvas--memories">
        {parsedId === null ? (
          <MemoryMissing memoryId={route.rawId} invalid />
        ) : (
          <MemoryReadView key={parsedId} memoryId={parsedId} />
        )}
      </div>
    </div>
  );
}
