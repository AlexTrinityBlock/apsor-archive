import { useEffect, useMemo, useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { Button } from "../component/Button";
import { EmptyState } from "../component/EmptyState";
import { Icon } from "../component/Icon";
import { PageHeader } from "../component/PageHeader";
import { QueryState } from "../component/QueryState";
import { SearchField } from "../component/SearchField";
import {
  getListTrashQueryKey,
  listTrash,
  useGetTrashTotals,
  useSearchTrash,
} from "../generated-apis-types/trash/trash";
import type { TrashSearchHitSchema } from "../generated-apis-types/schemas";
import { useI18n } from "../i18n";
import { formatBytes } from "../../lib/format";
import { CleanupNotices } from "./component/CleanupNotices";
import { EmptyBasketDialog } from "./component/EmptyBasketDialog";
import {
  TrashEntryRow,
  TrashInsideFileRow,
  TrashInsideFolderRow,
  TrashLocationRow,
} from "./component/TrashRows";
import { TrashCrumbTrail } from "./component/TrashCrumbTrail";
import { useFocusEntry, useSearchDraft } from "./hook/useTrashPageUrl";
import { restoreKey, useTrashRestore, type TrashRestoreState } from "./hook/useTrashRestore";
import {
  parentPath,
  readTrashUrl,
  TRASH_VIEW_STORAGE_KEY,
  trashCrumbs,
  trashUrl,
  type TrashUrlState,
  type TrashView,
} from "./trash-rules";
import "./trash.css";

/** How many pages "Show where it was" loads while looking for its entry. */
const FOCUS_PAGE_LIMIT = 40;

function storedView(): TrashView {
  try {
    return window.localStorage.getItem(TRASH_VIEW_STORAGE_KEY) === "recent"
      ? "recent"
      : "location";
  } catch {
    return "location";
  }
}

function rememberView(view: TrashView): void {
  try {
    window.localStorage.setItem(TRASH_VIEW_STORAGE_KEY, view);
  } catch {
    // Storage may be unavailable; the URL still carries the choice.
  }
}

/**
 * The paper basket: everything set aside from the File library, by original
 * location or newest first, with a name search. Nothing here is ever erased
 * automatically; Delete forever and Empty are the person's own steps.
 */
export function TrashPage() {
  const { t, formatNumber } = useI18n();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const state = useMemo(() => readTrashUrl(params, storedView()), [params]);
  const [draft, setDraft] = useSearchDraft(state.query, setParams);
  const [emptying, setEmptying] = useState(false);
  const totals = useGetTrashTotals();
  const basketTotals = totals.data ?? null;
  const basketEmpty = basketTotals !== null && basketTotals.entries === 0;
  const totalsLine = basketTotals
    ? t("trash.page.totals", {
        count: formatNumber(basketTotals.entries),
        size: formatBytes(basketTotals.size_bytes),
      })
    : null;
  const emptyButton = (
    <Button
      variant="ghost"
      size="sm"
      className="trash-empty-button"
      onClick={() => setEmptying(true)}
    >
      <Icon name="trash" size={14} />
      {t("trash.emptyAll.button")}
    </Button>
  );
  const showBasket = !basketEmpty || state.query.length > 0;

  return (
    <div className="content-container trash-page">
      <PageHeader
        eyebrow={t("trash.page.eyebrow")}
        title={t("trash.page.title")}
        description={t("trash.page.description")}
        actions={
          basketTotals && !basketEmpty ? (
            <span className="trash-header-action">{emptyButton}</span>
          ) : undefined
        }
      />

      <CleanupNotices />

      {showBasket ? (
        <>
          <TrashToolbar
            state={state}
            draft={draft}
            onDraft={setDraft}
            totalsLine={totalsLine}
            onView={(view) => {
              rememberView(view);
              navigate(trashUrl({ view, location: state.location }));
            }}
          />
          {state.query ? (
            <SearchResults query={state.query} onClear={() => setDraft("")} />
          ) : (
            <BasketList state={state} />
          )}
          {totalsLine ? <p className="trash-totals trash-totals--below">{totalsLine}</p> : null}
          <p className="trash-note">
            <Icon name="info" size={14} />
            <span>{t("trash.page.note")}</span>
          </p>
          {basketEmpty ? null : <div className="trash-footer-action">{emptyButton}</div>}
        </>
      ) : (
        <EmptyState
          icon="paperBasket"
          title={t("trash.empty.title")}
          description={t("trash.empty.description")}
        />
      )}

      {emptying ? (
        <EmptyBasketDialog
          onClose={() => setEmptying(false)}
          onEmptied={() => {
            setEmptying(false);
            navigate(trashUrl({ view: state.view }), { replace: true });
          }}
        />
      ) : null}
    </div>
  );
}

function TrashToolbar({
  state,
  draft,
  onDraft,
  totalsLine,
  onView,
}: {
  readonly state: TrashUrlState;
  readonly draft: string;
  readonly onDraft: (value: string) => void;
  readonly totalsLine: string | null;
  readonly onView: (view: TrashView) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="trash-toolbar">
      <SearchField
        value={draft}
        onChange={onDraft}
        onSubmit={onDraft}
        label={t("trash.search.label")}
        placeholder={t("trash.search.placeholder")}
        submitLabel={t("trash.search.submit")}
      />
      {state.query ? null : (
        <div className="trash-toolbar__row">
          <div className="tabs" role="group" aria-label={t("trash.view.label")}>
            {(["location", "recent"] as const).map((view) => (
              <button
                key={view}
                type="button"
                className={state.view === view ? "tab is-active" : "tab"}
                aria-pressed={state.view === view}
                onClick={() => onView(view)}
              >
                {t(view === "location" ? "trash.view.location" : "trash.view.recent")}
              </button>
            ))}
          </div>
          {totalsLine ? <span className="trash-totals">{totalsLine}</span> : null}
        </div>
      )}
      {!state.query && state.view === "location" ? (
        <TrashCrumbsNav location={state.location} />
      ) : null}
    </div>
  );
}

/** By location (locations first, then entries) or newest first, 50 at a time. */
function BasketList({ state }: { readonly state: TrashUrlState }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [, setParams] = useSearchParams();
  const restore = useTrashRestore();
  const listParams = {
    view: state.view,
    location: state.view === "location" ? state.location : "/",
  };
  const list = useInfiniteQuery({
    queryKey: [...getListTrashQueryKey(listParams), "pages"],
    queryFn: ({ pageParam }) => listTrash({ ...listParams, cursor: pageParam ?? undefined }),
    initialPageParam: null as number | null,
    getNextPageParam: (page) => page.next_cursor ?? null,
  });
  const pages = list.data?.pages ?? [];
  const locations = state.view === "location" ? (pages[0]?.locations ?? []) : [];
  const entries = pages.flatMap((page) => page.entries);
  const levelEmpty = list.isSuccess && locations.length === 0 && entries.length === 0;

  const focusLoaded = entries.some((entry) => entry.id === state.focus);
  useFocusEntry(state.focus, focusLoaded, setParams);

  // "Show where it was" may point past the first 50: load pages until the
  // entry is there (or the list ends), so it can be scrolled to and marked.
  const { fetchNextPage, hasNextPage, isFetchingNextPage, isFetchNextPageError } = list;
  useEffect(() => {
    if (
      state.focus !== null &&
      !focusLoaded &&
      hasNextPage &&
      !isFetchingNextPage &&
      !isFetchNextPageError &&
      pages.length < FOCUS_PAGE_LIMIT
    ) {
      void fetchNextPage();
    }
  }, [
    fetchNextPage,
    focusLoaded,
    hasNextPage,
    isFetchNextPageError,
    isFetchingNextPage,
    pages.length,
    state.focus,
  ]);

  // After the last item at a level is restored, step up one level.
  useEffect(() => {
    if (state.view === "location" && state.location !== "/" && levelEmpty && !list.isFetching) {
      navigate(trashUrl({ view: "location", location: parentPath(state.location) }), {
        replace: true,
      });
    }
  }, [levelEmpty, list.isFetching, navigate, state.location, state.view]);

  return (
    <QueryState loading={list.isPending} error={list.error} loadingLabel={t("trash.page.loading")}>
      <ul className="trash-list" aria-label={t("trash.page.listLabel")}>
        {locations.map((location) => (
          <TrashLocationRow key={location.path} location={location} />
        ))}
        {entries.map((entry) => {
          const key = restoreKey({ kind: "entry", id: entry.id });
          return (
            <TrashEntryRow
              key={entry.id}
              entry={entry}
              showLocation={state.view === "recent"}
              highlighted={state.focus === entry.id}
              pending={restore.pendingKeys.has(key)}
              error={restore.errors[key]}
              onRestore={() =>
                void restore.restore({ kind: "entry", id: entry.id, name: entry.name })
              }
            />
          );
        })}
      </ul>
      {list.hasNextPage ? (
        <div className="trash-more">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => void list.fetchNextPage()}
            disabled={list.isFetchingNextPage}
          >
            {list.isFetchingNextPage ? t("trash.more.loading") : t("trash.more.show")}
          </Button>
          {list.isFetchNextPageError ? (
            <p className="trash-row__error" role="alert">
              {t("trash.more.error")}
            </p>
          ) : null}
        </div>
      ) : null}
    </QueryState>
  );
}

function TrashCrumbsNav({ location }: { readonly location: string }) {
  const { t } = useI18n();
  const crumbs = trashCrumbs(location);
  return (
    <TrashCrumbTrail
      root={
        crumbs.length === 0 ? (
          <span aria-current="page">{t("trash.crumb.root")}</span>
        ) : (
          <Link to={trashUrl({ view: "location" })}>{t("trash.crumb.root")}</Link>
        )
      }
      crumbs={crumbs}
      href={(path) => trashUrl({ view: "location", location: path })}
    />
  );
}

function SearchHitRow({
  hit,
  query,
  restore,
}: {
  readonly hit: TrashSearchHitSchema;
  readonly query: string;
  readonly restore: TrashRestoreState;
}) {
  if (hit.kind === "entry") {
    const key = restoreKey({ kind: "entry", id: hit.entry.id });
    return (
      <TrashEntryRow
        entry={hit.entry}
        showLocation
        query={query}
        pending={restore.pendingKeys.has(key)}
        error={restore.errors[key]}
        onRestore={() =>
          void restore.restore({ kind: "entry", id: hit.entry.id, name: hit.entry.name })
        }
      />
    );
  }
  if (hit.kind === "file" && hit.file_id) {
    const fileId = hit.file_id;
    const key = restoreKey({ kind: "file", id: fileId });
    return (
      <TrashInsideFileRow
        file={{
          file_id: fileId,
          name: hit.name,
          size_bytes: hit.size_bytes ?? 0,
          original_path: hit.original_path,
        }}
        query={query}
        insideName={hit.entry.name}
        pending={restore.pendingKeys.has(key)}
        error={restore.errors[key]}
        onRestore={() => void restore.restore({ kind: "file", id: fileId, name: hit.name })}
      />
    );
  }
  return (
    <TrashInsideFolderRow
      entryId={hit.entry.id}
      folder={{ name: hit.name, path: hit.path ?? "/" }}
      query={query}
      insideName={hit.entry.name}
    />
  );
}

/** Name matches across the basket, inside deleted folders included. */
function SearchResults({
  query,
  onClear,
}: {
  readonly query: string;
  readonly onClear: () => void;
}) {
  const { t, formatNumber } = useI18n();
  const restore = useTrashRestore();
  const search = useSearchTrash({ q: query, path: "/" });
  const hits = search.data?.hits ?? [];
  return (
    <QueryState
      loading={search.isPending}
      error={search.error}
      loadingLabel={t("trash.page.loading")}
    >
      <p className="visually-hidden" aria-live="polite">
        {t("trash.search.count", { count: formatNumber(hits.length) })}
      </p>
      {search.data?.truncated ? (
        <p className="trash-note" role="status">
          <Icon name="info" size={14} />
          <span>
            {t("trash.search.truncated", { count: formatNumber(hits.length) })}
          </span>
        </p>
      ) : null}
      {hits.length === 0 ? (
        <div className="trash-no-match">
          <p>{t("trash.search.none", { q: query })}</p>
          <p className="trash-muted">{t("trash.search.hint")}</p>
          <button type="button" className="trash-text-button" onClick={onClear}>
            {t("trash.search.clear")}
          </button>
        </div>
      ) : (
        <ul className="trash-list" aria-label={t("trash.page.listLabel")}>
          {hits.map((hit) => (
            <SearchHitRow
              key={`${hit.kind}-${hit.entry.id}-${hit.file_id ?? hit.path ?? ""}`}
              hit={hit}
              query={query}
              restore={restore}
            />
          ))}
        </ul>
      )}
    </QueryState>
  );
}
