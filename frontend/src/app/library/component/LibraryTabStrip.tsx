import { useI18n, type TranslationKey } from "../../i18n";

export type LibraryCollection = "files" | "shared";

interface LibraryTabStripProps {
  readonly active: LibraryCollection;
  readonly onSelect: (collection: LibraryCollection) => void;
}

/**
 * The Library's tabs. Memories are not a Library collection: they live on the
 * Timeline in the side navigation, so the Library only switches between the
 * account's own files and the items other accounts shared with it. The tabs
 * carry no counts (the status line beside them does), so their widths never
 * change when the active tab changes.
 */
export const LIBRARY_TABS: readonly {
  readonly collection: LibraryCollection;
  readonly labelKey: TranslationKey;
}[] = [
  { collection: "files", labelKey: "library.toolbar.filesTab" },
  { collection: "shared", labelKey: "library.toolbar.sharedTab" },
];

/** The tab id used by the shared `library-panel` tabpanel. */
export function libraryTabId(collection: LibraryCollection): string {
  return `library-tab-${collection}`;
}

/** Files · Shared with me. */
export function LibraryTabStrip({ active, onSelect }: LibraryTabStripProps) {
  const { t } = useI18n();

  return (
    <div className="tabs" role="tablist" aria-label={t("library.toolbar.workspaceTabs")}>
      {LIBRARY_TABS.map(({ collection, labelKey }) => {
        const selected = active === collection;
        return (
          <button
            key={collection}
            type="button"
            role="tab"
            id={libraryTabId(collection)}
            aria-selected={selected}
            aria-controls="library-panel"
            className={selected ? "tab is-active" : "tab"}
            onClick={() => onSelect(collection)}
          >
            {t(labelKey)}
          </button>
        );
      })}
    </div>
  );
}
