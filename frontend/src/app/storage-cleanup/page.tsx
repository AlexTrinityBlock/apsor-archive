import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { Button } from "../component/Button";
import { Icon } from "../component/Icon";
import { PageHeader } from "../component/PageHeader";
import { Panel } from "../component/Panel";
import { QueryState } from "../component/QueryState";
import { StatCard } from "../component/StatCard";
import { useToast } from "../component/Toast";
import {
  getGetStorageUsageQueryKey,
  getListStorageCleanupRunsQueryKey,
  useGetStorageUsage,
  useListStorageCleanupRuns,
} from "../generated-apis-types/storage-cleanup/storage-cleanup";
import type {
  StorageCleanupPreviewSchema,
  StorageCleanupRunSchema,
} from "../generated-apis-types/schemas";
import { useI18n } from "../i18n";
import { formatBytes } from "../../lib/format";
import { CleanupConfirmDialog } from "./component/CleanupConfirmDialog";
import { CleanupHistory } from "./component/CleanupHistory";
import { CleanupOptionPanel } from "./component/CleanupOptionPanel";
import { UsageTable } from "./component/UsageTable";
import { RUN_POLL_MS, isActiveStatus, progressPercent } from "./cleanup-rules";
import "./storage-cleanup.css";

interface Confirming {
  readonly preview: StorageCleanupPreviewSchema;
  readonly done: () => void;
}

type CleanupOptions = Pick<
  StorageCleanupRunSchema,
  "action" | "older_than_days" | "keep_versions"
>;

/**
 * Root-only Storage cleanup: per-account reclaimable storage (counts and
 * sizes only), two cleanup actions with a preview, a password-confirmed run
 * that the worker carries out, live progress, and the audit history.
 */
export function StorageCleanupPage() {
  const { t, formatNumber } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  // Counting walks every account's history, so it runs on demand (page open,
  // Refresh, a finished run), never on focus or a timer.
  const usage = useGetStorageUsage({
    query: { staleTime: 5 * 60_000, refetchOnWindowFocus: false },
  });
  const runs = useListStorageCleanupRuns({
    query: {
      refetchInterval: (query) =>
        query.state.data?.runs.some((run) => isActiveStatus(run.status)) ? RUN_POLL_MS : false,
    },
  });
  const [confirming, setConfirming] = useState<Confirming | null>(null);
  const history = useMemo(() => runs.data?.runs ?? [], [runs.data]);
  const activeRun = history.find((run) => isActiveStatus(run.status)) ?? null;
  const accounts = useMemo(() => usage.data?.accounts ?? [], [usage.data]);

  // When the run being watched ends, say so once and refresh the figures.
  const watched = useRef<number | null>(null);
  useEffect(() => {
    if (activeRun !== null) {
      watched.current = activeRun.id;
      return;
    }
    const finishedId = watched.current;
    if (finishedId === null) {
      return;
    }
    const finished = history.find((run) => run.id === finishedId);
    if (!finished) {
      return;
    }
    watched.current = null;
    void queryClient.invalidateQueries({ queryKey: getGetStorageUsageQueryKey() });
    if (finished.status === "failed") {
      toast.error(t("trash.admin.run.failed"));
    } else {
      toast.success(
        t("trash.admin.run.finished", {
          items: formatNumber(finished.items_deleted),
          size: formatBytes(finished.bytes_deleted),
        }),
      );
    }
  }, [activeRun, formatNumber, history, queryClient, t, toast]);

  const targetName = useCallback(
    (userId: number | null | undefined, username: string | null) => {
      if (userId === null || userId === undefined) {
        return t("trash.admin.form.allAccounts");
      }
      const known = username ?? accounts.find((row) => row.user_id === userId)?.username;
      return known ? `@${known}` : `#${userId}`;
    },
    [accounts, t],
  );

  const optionsLabel = useCallback(
    (options: CleanupOptions) => {
      const age =
        options.older_than_days > 0
          ? t("trash.admin.options.olderThan", { days: formatNumber(options.older_than_days) })
          : t("trash.admin.options.anyAge");
      return options.action === "prune_versions"
        ? `${age} · ${t("trash.admin.options.keep", {
            count: formatNumber(options.keep_versions),
          })}`
        : age;
    },
    [formatNumber, t],
  );

  const refresh = () => {
    void usage.refetch();
    void runs.refetch();
  };

  return (
    <div className="content-container cleanup-page">
      <PageHeader
        eyebrow={t("trash.admin.eyebrow")}
        title={t("trash.admin.title")}
        description={t("trash.admin.description")}
        meta={
          usage.data ? (
            <span>
              {t(
                accounts.length === 1
                  ? "trash.admin.accountsCountOne"
                  : "trash.admin.accountsCountOther",
                { count: formatNumber(accounts.length) },
              )}
            </span>
          ) : undefined
        }
        actions={
          <Button
            variant="ghost"
            size="sm"
            onClick={refresh}
            disabled={usage.isFetching || runs.isFetching}
          >
            <Icon name="ring" size={14} />
            {t("trash.admin.refresh")}
          </Button>
        }
      />

      {activeRun ? <RunStatus run={activeRun} /> : null}

      <QueryState
        loading={usage.isPending}
        error={usage.error}
        loadingLabel={t("trash.admin.loading")}
      >
        {usage.data ? (
          <>
            <div className="cleanup-stats">
              <StatCard
                label={t("trash.admin.stats.basketLabel")}
                value={formatBytes(usage.data.basket_bytes)}
                note={t("trash.admin.stats.basketNote", {
                  count: formatNumber(usage.data.basket_entries),
                  size: formatBytes(usage.data.basket_bytes),
                })}
                accent="ochre"
              />
              <StatCard
                label={t("trash.admin.stats.versionsLabel")}
                value={formatBytes(usage.data.old_version_bytes)}
                note={t("trash.admin.stats.versionsNote", {
                  count: formatNumber(usage.data.old_versions),
                  size: formatBytes(usage.data.old_version_bytes),
                })}
                accent="moss"
              />
            </div>
            <Panel title={t("trash.admin.table.title")} className="cleanup-accounts">
              <UsageTable accounts={accounts} />
              <p className="cleanup-note">
                <Icon name="info" size={14} />
                <span>{t("trash.admin.privacyNote")}</span>
              </p>
            </Panel>
            <div className="cleanup-actions">
              {(["empty_basket", "prune_versions"] as const).map((action) => (
                <CleanupOptionPanel
                  key={action}
                  action={action}
                  accounts={accounts}
                  busy={activeRun !== null}
                  onRun={(preview, done) => setConfirming({ preview, done })}
                />
              ))}
            </div>
          </>
        ) : null}
      </QueryState>

      <Panel title={t("trash.admin.history.title")} className="cleanup-history-panel">
        <QueryState
          loading={runs.isPending}
          error={runs.error}
          loadingLabel={t("trash.admin.history.loading")}
        >
          <CleanupHistory
            runs={history}
            optionsLabel={optionsLabel}
            targetLabel={(run) => targetName(run.target_user_id, run.target_username)}
          />
        </QueryState>
      </Panel>

      {confirming ? (
        <CleanupConfirmDialog
          preview={confirming.preview}
          targetLabel={targetName(confirming.preview.user_id, null)}
          optionsLabel={optionsLabel(confirming.preview)}
          onClose={() => setConfirming(null)}
          onStarted={(run) => {
            confirming.done();
            setConfirming(null);
            watched.current = run.id;
            toast.success(t("trash.admin.run.started"));
            void queryClient.invalidateQueries({
              queryKey: getListStorageCleanupRunsQueryKey(),
            });
          }}
        />
      ) : null}
    </div>
  );
}

/** Live progress of the queued or running cleanup. */
function RunStatus({ run }: { readonly run: StorageCleanupRunSchema }) {
  const { t, formatNumber } = useI18n();
  const percent = progressPercent(run.accounts_done, run.accounts_total);
  return (
    <Panel className="cleanup-run" role="status" aria-live="polite">
      <p className="cleanup-run__line">
        <Icon name="ring" size={14} />
        {run.status === "queued"
          ? t("trash.admin.run.queued")
          : t("trash.admin.run.progress", {
              done: formatNumber(run.accounts_done),
              total: formatNumber(run.accounts_total),
              items: formatNumber(run.items_deleted),
              size: formatBytes(run.bytes_deleted),
            })}
      </p>
      <div
        className="cleanup-run__bar"
        role="progressbar"
        aria-label={t("trash.admin.run.progressLabel")}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
      >
        <span style={{ width: `${percent}%` }} />
      </div>
    </Panel>
  );
}
