import { Button } from "../../component/Button";
import { EmptyState } from "../../component/EmptyState";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { useUploadLimit } from "../hook/useUploadLimit";

interface LibraryEmptyStateProps {
  readonly path: string;
  readonly query: string;
  readonly onUpload: () => void;
  readonly onNewFolder: () => void;
  readonly onClearSearch: () => void;
  readonly onOpenRoot: () => void;
}

/** Empty, first-run, and no-match states for the Files tab. */
export function LibraryEmptyState({
  path,
  query,
  onUpload,
  onNewFolder,
  onClearSearch,
  onOpenRoot,
}: LibraryEmptyStateProps) {
  const { t } = useI18n();
  const uploadLimit = useUploadLimit();
  if (query) {
    return (
      <EmptyState
        icon="search"
        eyebrow={t("library.empty.searchEyebrow")}
        title={t("library.empty.noMatchTitle", { query })}
        description={t("library.empty.noMatchDescription")}
        className="library-empty"
        action={
          <Button variant="secondary" size="sm" onClick={onClearSearch}>
            {t("library.empty.clearSearch")}
          </Button>
        }
      />
    );
  }

  const isRoot = path === "/";
  return (
    <EmptyState
      icon={isRoot ? "library" : "folder"}
      eyebrow={
        isRoot ? t("library.empty.firstRunEyebrow") : t("library.empty.folderEyebrow")
      }
      title={isRoot ? t("library.empty.rootTitle") : t("library.empty.folderTitle")}
      description={
        isRoot
          ? t("library.empty.rootDescription")
          : t("library.empty.folderDescription", { path })
      }
      className="library-empty"
      aside={
        <span className="library-dropzone__hint">
          <Icon name="arrow-down" size={14} />
          {t("library.empty.dropZone", { limit: uploadLimit.label })}
        </span>
      }
      action={
        <div className="empty-state__actions">
          <Button variant="ink" size="sm" onClick={onUpload}>
            <Icon name="plus" size={15} />
            {t("library.common.uploadFile")}
          </Button>
          <Button variant="secondary" size="sm" onClick={onNewFolder}>
            <Icon name="folder" size={15} />
            {t("library.common.newFolder")}
          </Button>
          {isRoot ? null : (
            <Button variant="ghost" size="sm" onClick={onOpenRoot}>
              {t("library.common.backToRoot")}
            </Button>
          )}
        </div>
      }
    />
  );
}
