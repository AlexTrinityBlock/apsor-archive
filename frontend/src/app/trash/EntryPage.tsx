import { useEffect } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { Icon } from "../component/Icon";
import { QueryState } from "../component/QueryState";
import { useToast } from "../component/Toast";
import { useGetTrashEntry } from "../generated-apis-types/trash/trash";
import type { TrashEntryDetailSchema } from "../generated-apis-types/schemas";
import { useI18n } from "../i18n";
import { ApiError } from "../../apis/fetch-client";
import { TrashCrumbTrail } from "./component/TrashCrumbTrail";
import {
  TrashEntryRow,
  TrashInsideFileRow,
  TrashInsideFolderRow,
} from "./component/TrashRows";
import { restoreKey, useTrashRestore, type TrashRestoreState } from "./hook/useTrashRestore";
import {
  normalizeTrashPath,
  parentPath,
  trashCrumbs,
  trashEntryUrl,
  trashUrl,
} from "./trash-rules";
import "./trash.css";

/** Only the entry itself being gone means "no longer in the basket". */
function isEntryGone(error: unknown): boolean {
  return (
    error instanceof ApiError && error.status === 404 && error.code === "trash_entry_not_found"
  );
}

/** A 404 for a level that is not (or no longer) inside an entry that still exists. */
function isLevelGone(error: unknown, path: string): boolean {
  return (
    path !== "/" && error instanceof ApiError && error.status === 404 && !isEntryGone(error)
  );
}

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
  const gone = !valid || isEntryGone(query.error);
  const levelGone = valid && isLevelGone(query.error, path);
  // The back link shows where the entry sits; once it is gone there is nothing to show.
  const back = detail ? trashUrl({ focus: detail.entry.id }) : trashUrl();
  const basket = trashUrl();

  // A sub-path that does not exist in this entry: open the entry at its root.
  useEffect(() => {
    if (levelGone) {
      toast.info(t("trash.entry.levelGone"));
      navigate(trashEntryUrl(entryId), { replace: true });
    }
  }, [entryId, levelGone, navigate, t, toast]);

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
        loading={query.isPending || levelGone}
        error={levelGone ? null : query.error}
        loadingLabel={t("trash.entry.loading")}
      >
        {detail ? (
          <EntryLevel
            detail={detail}
            path={path}
            back={basket}
            restore={restore}
            onEntryRestored={() => navigate(basket, { replace: true })}
            onAllRestored={() => {
              toast.info(t("trash.entry.allRestored", { name: detail.entry.name }));
              navigate(basket, { replace: true });
            }}
            onLevelEmptied={() =>
              navigate(trashEntryUrl(detail.entry.id, parentPath(path)), { replace: true })
            }
          />
        ) : null}
      </QueryState>
    </div>
  );
}

function EntryLevel({
  detail,
  path,
  back,
  restore,
  onEntryRestored,
  onAllRestored,
  onLevelEmptied,
}: {
  readonly detail: TrashEntryDetailSchema;
  readonly path: string;
  readonly back: string;
  readonly restore: TrashRestoreState;
  readonly onEntryRestored: () => void;
  readonly onAllRestored: () => void;
  readonly onLevelEmptied: () => void;
}) {
  const { t, formatNumber } = useI18n();
  const navigate = useNavigate();
  const entryKey = restoreKey({ kind: "entry", id: detail.entry.id });
  const levelItems = detail.folders.length + detail.files.length;
  return (
    <>
      <ul className="trash-list trash-list--hero">
        <TrashEntryRow
          entry={detail.entry}
          pending={restore.pendingKeys.has(entryKey)}
          error={restore.errors[entryKey]}
          onRestore={() =>
            void restore
              .restore({ kind: "entry", id: detail.entry.id, name: detail.entry.name })
              .then((result) => {
                if (result) {
                  onEntryRestored();
                }
              })
          }
          onDeleted={() => navigate(back, { replace: true })}
        />
      </ul>

      <TrashCrumbTrail
        root={
          path === "/" ? (
            <span aria-current="page">{detail.entry.name}</span>
          ) : (
            <Link to={trashEntryUrl(detail.entry.id)}>{detail.entry.name}</Link>
          )
        }
        crumbs={trashCrumbs(path)}
        href={(crumbPath) => trashEntryUrl(detail.entry.id, crumbPath)}
      />

      {levelItems === 0 ? (
        <p className="trash-muted">{t("trash.entry.emptyLevel")}</p>
      ) : (
        <ul
          className="trash-list"
          aria-label={t("trash.entry.listLabel", { name: detail.entry.name })}
        >
          {detail.folders.map((folder) => (
            <TrashInsideFolderRow key={folder.path} entryId={detail.entry.id} folder={folder} />
          ))}
          {detail.files.map((file) => {
            const key = restoreKey({ kind: "file", id: file.file_id });
            return (
              <TrashInsideFileRow
                key={file.file_id}
                file={file}
                pending={restore.pendingKeys.has(key)}
                error={restore.errors[key]}
                onRestore={() =>
                  void restore
                    .restore({ kind: "file", id: file.file_id, name: file.name })
                    .then((result) => {
                      if (result?.entry_removed) {
                        onAllRestored();
                      } else if (result && path !== "/" && levelItems === 1) {
                        // The last item at this level came back: step up a level.
                        onLevelEmptied();
                      }
                    })
                }
              />
            );
          })}
        </ul>
      )}
      {detail.files_truncated ? (
        <p className="trash-note" role="status">
          <Icon name="info" size={14} />
          <span>
            {t("trash.entry.filesTruncated", { count: formatNumber(detail.files.length) })}
          </span>
        </p>
      ) : null}
      <p className="trash-note">
        <Icon name="info" size={14} />
        <span>{t("trash.entry.partialHint")}</span>
      </p>
    </>
  );
}
