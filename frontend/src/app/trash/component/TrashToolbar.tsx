import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { SearchField } from "../../component/SearchField";
import { useI18n } from "../../i18n";

/**
 * Restore selected, Empty, the status line (the whole basket, the match
 * count, or the selection), and the name search. There is no "restore all":
 * restoring everything is Select all, then Restore selected.
 */
export function TrashToolbar({
  selectedCount,
  restoreDisabled,
  emptyDisabled,
  status,
  draft,
  onDraft,
  onRestoreSelected,
  onEmpty,
}: {
  readonly selectedCount: number;
  readonly restoreDisabled: boolean;
  readonly emptyDisabled: boolean;
  readonly status: string | null;
  readonly draft: string;
  readonly onDraft: (value: string) => void;
  readonly onRestoreSelected: () => void;
  readonly onEmpty: () => void;
}) {
  const { t, formatNumber } = useI18n();
  return (
    <div className="trash-toolbar">
      <div className="trash-toolbar__buttons">
        <Button
          variant="secondary"
          size="sm"
          disabled={restoreDisabled}
          onClick={onRestoreSelected}
        >
          <Icon name="history" size={14} />
          {selectedCount > 0
            ? t("trash.toolbar.restoreSelectedCount", { count: formatNumber(selectedCount) })
            : t("trash.toolbar.restoreSelected")}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          className="trash-empty-button"
          disabled={emptyDisabled}
          onClick={onEmpty}
        >
          <Icon name="trash" size={14} />
          {t("trash.emptyAll.button")}
        </Button>
      </div>
      <p
        className={selectedCount > 0 ? "trash-totals is-selection" : "trash-totals"}
        aria-live="polite"
      >
        {status}
      </p>
      <div className="trash-toolbar__search">
        <SearchField
          value={draft}
          onChange={onDraft}
          onSubmit={onDraft}
          label={t("trash.search.label")}
          placeholder={t("trash.search.placeholder")}
          submitLabel={t("trash.search.submit")}
        />
      </div>
    </div>
  );
}
