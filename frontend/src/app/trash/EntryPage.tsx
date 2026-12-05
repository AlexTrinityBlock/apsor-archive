import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { Icon } from "../component/Icon";
import { QueryState } from "../component/QueryState";
import { useToast } from "../component/Toast";
import { useGetTrashEntry } from "../generated-apis-types/trash/trash";
import { useI18n } from "../i18n";
import { ApiError } from "../../apis/fetch-client";
import {
  TrashEntryRow,
  TrashInsideFileRow,
  TrashInsideFolderRow,
} from "./component/TrashRows";
import { restoreKey, useTrashRestore } from "./hook/useTrashRestore";
import { normalizeTrashPath, trashCrumbs, trashEntryUrl, trashUrl } from "./trash-rules";
import "./trash.css";

/**
 * Inside one deleted folder entry. The entry itself is the summary band; its
 * subfolders navigate, and each file can be restored on its own while the rest
 * of the folder stays in the basket.
 */
export function TrashEntryPage() {
  const { t } = useI18n();
  const toast = useToast();
  const navigate = useNavigate();
  const { entryId: rawId } = useParams<{ entryId: string }>();
  const [params] = useSearchParams();
  const entryId = Number(rawId);
  const valid = Number.isSafeInteger(entryId) && entryId > 0;
  const path = normalizeTrashPath(params.get("path"));
  const query = useGetTrashEntry(entryId, { path }, { query: { enabled: valid } });
  const restore = useTrashRestore();
  const detail = query.data;
  const gone =
    !valid || (query.error instanceof ApiError && query.error.status === 404);
  const back = detail
    ? trashUrl({ view: "location", location: detail.entry.original_parent })
    : trashUrl();

  if (gone) {
    return (
      <div className="content-container trash-page">
        <Link to={trashUrl()} className="trash-back">
          <Icon name="arrow-right" size={14} className="trash-back__icon" />
          {t("trash.entry.back")}
        </Link>
        <p className="trash-no-match" role="status">
          {t("trash.entry.gone")}
        </p>
      </div>
    );
  }

  return (
    <div className="content-container trash-page">
      <Link to={back} className="trash-back">
        <Icon name="arrow-right" size={14} className="trash-back__icon" />
        {t("trash.entry.back")}
      </Link>
      <QueryState
        loading={query.isPending}
        error={query.error}
        loadingLabel={t("trash.entry.loading")}
      >
        {detail ? (
          <>
            <ul className="trash-list trash-list--hero">
              <TrashEntryRow
                entry={detail.entry}
                hero
                pending={
                  restore.pendingKey === restoreKey({ kind: "entry", id: detail.entry.id })
                }
                error={restore.errors[restoreKey({ kind: "entry", id: detail.entry.id })]}
                onRestore={() =>
                  void restore
                    .restore({ kind: "entry", id: detail.entry.id, name: detail.entry.name })
                    .then((result) => {
                      if (result) {
                        navigate(back, { replace: true });
                      }
                    })
                }
                onDeleted={() => navigate(back, { replace: true })}
              />
            </ul>

            <nav className="trash-crumbs" aria-label={t("trash.crumb.aria")}>
              <ol>
                <li>
                  {path === "/" ? (
                    <span aria-current="page">{detail.entry.name}</span>
                  ) : (
                    <Link to={trashEntryUrl(detail.entry.id)}>{detail.entry.name}</Link>
                  )}
                </li>
                {trashCrumbs(path).map((crumb, index, all) => (
                  <li key={crumb.path}>
                    <Icon name="chevron-right" size={12} aria-hidden="true" />
                    {index === all.length - 1 ? (
                      <span aria-current="page">{crumb.name}</span>
                    ) : (
                      <Link to={trashEntryUrl(detail.entry.id, crumb.path)}>{crumb.name}</Link>
                    )}
                  </li>
                ))}
              </ol>
            </nav>

            {detail.folders.length + detail.files.length === 0 ? (
              <p className="trash-muted">{t("trash.entry.emptyLevel")}</p>
            ) : (
              <ul
                className="trash-list"
                aria-label={t("trash.entry.listLabel", { name: detail.entry.name })}
              >
                {detail.folders.map((folder) => (
                  <TrashInsideFolderRow
                    key={folder.path}
                    entryId={detail.entry.id}
                    folder={folder}
                  />
                ))}
                {detail.files.map((file) => {
                  const key = restoreKey({ kind: "file", id: file.file_id });
                  return (
                    <TrashInsideFileRow
                      key={file.file_id}
                      file={file}
                      pending={restore.pendingKey === key}
                      error={restore.errors[key]}
                      onRestore={() =>
                        void restore
                          .restore({ kind: "file", id: file.file_id, name: file.name })
                          .then((result) => {
                            if (result?.entry_removed) {
                              toast.info(
                                t("trash.entry.allRestored", { name: detail.entry.name }),
                              );
                              navigate(back, { replace: true });
                            }
                          })
                      }
                    />
                  );
                })}
              </ul>
            )}
            <p className="trash-note">
              <Icon name="info" size={14} />
              <span>{t("trash.entry.partialHint")}</span>
            </p>
          </>
        ) : null}
      </QueryState>
    </div>
  );
}
