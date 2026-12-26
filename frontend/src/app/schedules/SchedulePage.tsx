import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { Button, ButtonLink } from "../component/Button";
import { ConfirmDialog } from "../component/ConfirmDialog";
import { EmptyState } from "../component/EmptyState";
import { Icon } from "../component/Icon";
import { PageHeader } from "../component/PageHeader";
import { Panel } from "../component/Panel";
import { QueryState } from "../component/QueryState";
import { useToast } from "../component/Toast";
import {
  getGetAgentScheduleQueryKey,
  getListAgentApprovalsQueryKey,
  getAgentSchedule,
  getListAgentSchedulesQueryKey,
  useDeleteAgentSchedule,
  useGetAgentSchedule,
  useListAgentConversations,
  useRunAgentScheduleNow,
} from "../generated-apis-types/agent/agent";
import type {
  AgentScheduleDetailSchema,
  AgentScheduleRunSchema,
} from "../generated-apis-types/schemas";
import { translateApiError, useI18n } from "../i18n";
import { GrantList } from "./component/GrantList";
import { RunStatus } from "./component/RunStatus";
import { SchedulesHeader } from "./component/SchedulesHeader";
import { ScheduleDialog } from "./component/ScheduleDialog";
import { useScheduleCopy } from "./hook/useScheduleCopy";
import { scheduleModelText, useScheduleModels } from "./hook/useScheduleModels";
import { useScheduleToggle } from "./hook/useScheduleToggle";
import { useStoreSchedule } from "./hook/useStoreSchedule";
import {
  isRunActive,
  lastRunState,
  normalizeGrants,
  runState,
  scheduleTiming,
} from "./schedule-rules";
import { SCHEDULES_HOME_URL } from "./schedule-crumbs";
import { failureReason, formatRunTime, recurrenceText } from "./schedule-text";
import { waitForConversation } from "./wait-for-conversation";
import "./schedules.css";

const EDIT_PARAM = "edit";
// While a run is under way the page looks again, so its status settles.
const ACTIVE_REFRESH_MS = 5_000;
// An instruction longer than this starts clamped to six lines with Show all.
const INSTRUCTION_CLAMP_CHARS = 360;
const INSTRUCTION_CLAMP_LINES = 6;

/** One schedule: what happens next, what happened last, its rule, and its runs. */
export function SchedulePage() {
  const { t } = useI18n();
  const { scheduleId: rawId } = useParams<{ scheduleId: string }>();
  const scheduleId = Number.parseInt(rawId ?? "", 10);
  const valid = Number.isFinite(scheduleId) && scheduleId > 0;
  const query = useGetAgentSchedule(valid ? scheduleId : 0, {
    query: {
      enabled: valid,
      retry: false,
      refetchInterval: (current) =>
        current.state.data && isRunActive(current.state.data) ? ACTIVE_REFRESH_MS : false,
    },
  });

  if (!valid || (query.isError && !query.data)) {
    return (
      <div className="schedules-page">
        <SchedulesHeader view={{ kind: "detail", name: null }} />
        <div className="content-container schedules-canvas">
          <EmptyState
            icon="clock"
            eyebrow={t("schedules.page.eyebrow")}
            title={t("schedules.detail.notFound")}
            description=""
            action={
              <ButtonLink to={SCHEDULES_HOME_URL} variant="secondary" size="sm">
                {t("schedules.detail.backToList")}
              </ButtonLink>
            }
          />
        </div>
      </div>
    );
  }

  if (!query.data) {
    return (
      <div className="schedules-page">
        <SchedulesHeader view={{ kind: "detail", name: null }} />
        <div className="content-container schedules-canvas">
          <QueryState loading error={null} loadingLabel={t("schedules.detail.loading")}>
            {null}
          </QueryState>
        </div>
      </div>
    );
  }

  return <ScheduleDetail schedule={query.data} />;
}

function ScheduleDetail({ schedule }: { readonly schedule: AgentScheduleDetailSchema }) {
  const copy = useScheduleCopy();
  const { t } = copy;
  const { formatDate } = useI18n();
  const toast = useToast();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const store = useStoreSchedule();
  const [params, setParams] = useSearchParams();
  const [deleting, setDeleting] = useState(false);
  const [instructionOpen, setInstructionOpen] = useState(false);
  const { toggle, pending: toggling } = useScheduleToggle();
  const models = useScheduleModels();
  // Stops waiting for a first run's conversation once the page is left.
  const leaving = useRef<AbortController | null>(null);
  useEffect(() => () => leaving.current?.abort(), []);
  const runNow = useRunAgentScheduleNow();
  const remove = useDeleteAgentSchedule();
  // The Chat rail's list, shared and cached, says whether the conversation has news.
  const conversations = useListAgentConversations({ status: "active", limit: 100 });

  const editing = params.get(EDIT_PARAM) === "1";
  const setEditing = (open: boolean) => {
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        if (open) {
          next.set(EDIT_PARAM, "1");
        } else {
          next.delete(EDIT_PARAM);
        }
        return next;
      },
      { replace: !open },
    );
  };

  const conversationId = schedule.conversation_id;
  const conversationPath = conversationId === null ? null : `/chat/${conversationId}`;
  const unread =
    conversations.data?.resources.some(
      (conversation) => conversation.id === conversationId && conversation.unread,
    ) ?? false;
  const running = isRunActive(schedule);
  const lastState = lastRunState(schedule);
  const openConversationAction = (path: string | null) =>
    path === null
      ? undefined
      : { action: { label: t("schedules.detail.openConversation"), onAction: () => navigate(path) } };

  // Run now takes the person to the conversation to watch the run live. A
  // first run creates that conversation, so its id may need a few looks.
  const startRun = async () => {
    let updated: AgentScheduleDetailSchema;
    try {
      updated = await runNow.mutateAsync({ scheduleId: schedule.id });
      await store(updated);
    } catch (error) {
      toast.error(translateApiError(error, t));
      return;
    }
    const known = updated.conversation_id;
    toast.success(
      t("schedules.detail.runStarted", { name: schedule.name }),
      openConversationAction(known === null ? null : `/chat/${known}`),
    );
    leaving.current?.abort();
    const controller = new AbortController();
    leaving.current = controller;
    const id = await waitForConversation(
      known,
      () => getAgentSchedule(schedule.id, { signal: controller.signal }),
      { signal: controller.signal },
    );
    if (id !== null && !controller.signal.aborted) {
      navigate(`/chat/${id}`);
    }
  };

  const confirmDelete = async () => {
    try {
      await remove.mutateAsync({ scheduleId: schedule.id });
      queryClient.removeQueries({ queryKey: getGetAgentScheduleQueryKey(schedule.id) });
      await queryClient.invalidateQueries({ queryKey: getListAgentSchedulesQueryKey() });
      if (conversationId !== null) {
        // A waiting run's approval expired with the schedule.
        void queryClient.invalidateQueries({ queryKey: getListAgentApprovalsQueryKey(conversationId) });
      }
      toast.success(
        t("schedules.delete.done", { name: schedule.name }),
        openConversationAction(conversationPath),
      );
      navigate(SCHEDULES_HOME_URL);
    } catch (error) {
      setDeleting(false);
      toast.error(translateApiError(error, t));
    }
  };

  const longInstruction =
    schedule.instruction.length > INSTRUCTION_CLAMP_CHARS ||
    schedule.instruction.split("\n").length > INSTRUCTION_CLAMP_LINES;

  const actions = (
    <>
      <Button
        variant="primary"
        size="sm"
        disabled={running || runNow.isPending}
        onClick={() => void startRun()}
      >
        {running || runNow.isPending ? t("schedules.detail.running") : t("schedules.detail.runNow")}
      </Button>
      {conversationPath ? (
        <ButtonLink to={conversationPath} variant="secondary" size="sm">
          {t("schedules.detail.openConversation")}
          {unread ? (
            <span
              className="schedule-unread"
              role="img"
              aria-label={t("schedules.detail.unread")}
              title={t("schedules.detail.unread")}
            />
          ) : null}
        </ButtonLink>
      ) : null}
      <Button variant="secondary" size="sm" onClick={() => setEditing(true)}>
        <Icon name="pencil" size={14} />
        {t("schedules.detail.edit")}
      </Button>
    </>
  );

  return (
    <div className="schedules-page">
      <SchedulesHeader view={{ kind: "detail", name: schedule.name }} tools={actions} />
      <div className="content-container schedules-canvas">
        <PageHeader eyebrow={t("schedules.page.eyebrow")} title={schedule.name} />

        <div className="schedule-detail">
          <div className="schedule-detail__bar">
            <label className="schedule-detail__switch">
              <input
                className="switch-field__input"
                type="checkbox"
                role="switch"
                checked={schedule.enabled}
                disabled={toggling}
                aria-label={t("schedules.row.toggle", { name: schedule.name })}
                onChange={(event) => void toggle(schedule, event.currentTarget.checked)}
              />
              <span className="switch-field__track" aria-hidden="true">
                <span className="switch-field__thumb" />
              </span>
              <span className="schedule-detail__switch-label" aria-hidden="true">
                {schedule.enabled ? t("schedules.row.on") : t("schedules.row.paused")}
              </span>
            </label>
          </div>

          <StatusPanel schedule={schedule} />

          <Panel eyebrow={t("schedules.detail.scheduleHeading")} className="schedule-panel">
            <dl className="schedule-facts">
              <div>
                <dt>{t("schedules.detail.repeats")}</dt>
                <dd>{recurrenceText(scheduleTiming(schedule), copy)}</dd>
              </div>
              {models.ready ? (
                <div>
                  <dt>{t("schedules.detail.model")}</dt>
                  <dd>
                    {scheduleModelText(models, schedule.chat_endpoint_id ?? null, t, {
                      default: "schedules.detail.modelDefault",
                      unavailable: "schedules.detail.modelUnavailable",
                      plainDefault: "schedules.form.modelDefaultPlain",
                    })}
                  </dd>
                </div>
              ) : null}
              {schedule.recurrence === "interval" ? null : (
                <div>
                  <dt>{t("schedules.detail.zone")}</dt>
                  <dd>{schedule.time_zone}</dd>
                </div>
              )}
              <div>
                <dt>{t("schedules.detail.created")}</dt>
                <dd>
                  <time dateTime={schedule.created_at}>{formatDate(schedule.created_at)}</time>
                </dd>
              </div>
            </dl>
          </Panel>

          <Panel eyebrow={t("schedules.detail.instructionHeading")} className="schedule-panel">
            <p
              className={`schedule-instruction-text${longInstruction && !instructionOpen ? " is-clamped" : ""}`}
            >
              {schedule.instruction}
            </p>
            {longInstruction ? (
              <button
                type="button"
                className="schedule-link"
                aria-expanded={instructionOpen}
                onClick={() => setInstructionOpen((open) => !open)}
              >
                {instructionOpen ? t("schedules.detail.showLess") : t("schedules.detail.showAll")}
              </button>
            ) : null}
          </Panel>

          <Panel eyebrow={t("schedules.detail.googleHeading")} className="schedule-panel">
            {schedule.auto_approve.length === 0 ? (
              <p className="schedule-google-state">
                <Icon name="lock" size={14} />
                {t("schedules.detail.googleAsks")}
              </p>
            ) : (
              <>
                <p className="schedule-google-state">
                  <Icon name="info" size={14} />
                  {t("schedules.detail.googleAuto")}
                </p>
                <GrantList value={normalizeGrants(schedule.auto_approve)} />
              </>
            )}
          </Panel>

          <Panel eyebrow={t("schedules.detail.recentHeading")} className="schedule-panel">
            {schedule.recent_runs.length === 0 ? (
              <p className="schedule-muted">{t("schedules.detail.recentEmpty")}</p>
            ) : (
              <ol className="schedule-runs">
                {schedule.recent_runs.map((run) => (
                  <RecentRun key={`${run.entry_id}-${run.at}`} run={run} />
                ))}
              </ol>
            )}
          </Panel>

          <div className="schedule-danger">
            <Button variant="danger" size="sm" onClick={() => setDeleting(true)}>
              <Icon name="trash" size={14} />
              {t("schedules.delete.open")}
            </Button>
          </div>
        </div>

        {editing ? <ScheduleDialog schedule={schedule} onClose={() => setEditing(false)} /> : null}
        {deleting ? (
          <DeleteDialog
            name={schedule.name}
            pendingApproval={lastState === "waiting"}
            busy={remove.isPending}
            onKeep={() => setDeleting(false)}
            onDelete={() => void confirmDelete()}
          />
        ) : null}
      </div>
    </div>
  );
}

/** What happens next and what happened last, label above value. */
function StatusPanel({ schedule }: { readonly schedule: AgentScheduleDetailSchema }) {
  const { t, locale } = useScheduleCopy();
  const { formatRelative, formatDateTime } = useI18n();
  const lastRun = schedule.last_run;
  const lastState = lastRunState(schedule);
  const conversationId = schedule.conversation_id;

  let nextRun;
  if (isRunActive(schedule)) {
    nextRun = <span>{t("schedules.detail.runningNow")}</span>;
  } else if (!schedule.enabled || !schedule.next_run_at) {
    nextRun = <span>{t("schedules.row.paused")}</span>;
  } else {
    nextRun = (
      <time dateTime={schedule.next_run_at} title={formatDateTime(schedule.next_run_at)}>
        {formatRunTime(schedule.next_run_at, locale)}
        <span className="schedule-muted"> · {formatRelative(schedule.next_run_at)}</span>
      </time>
    );
  }

  let follow = null;
  if (lastRun && conversationId !== null && lastState === "failed") {
    follow = (
      <Link className="schedule-link" to={`/chat/${conversationId}#entry-${lastRun.entry_id}`}>
        {t("schedules.detail.viewRun")}
      </Link>
    );
  } else if (conversationId !== null && lastState === "waiting") {
    follow = (
      <Link className="schedule-link" to={`/chat/${conversationId}`}>
        {t("schedules.detail.reviewApproval")}
      </Link>
    );
  }

  return (
    <Panel eyebrow={t("schedules.detail.statusHeading")} className="schedule-panel">
      <dl className="schedule-facts">
        <div>
          <dt>{t("schedules.detail.nextRun")}</dt>
          <dd>{nextRun}</dd>
        </div>
        <div>
          <dt>{t("schedules.detail.lastRun")}</dt>
          <dd className="schedule-facts__stack">
            <span className="schedule-facts__line">
              {lastRun ? (
                <time dateTime={lastRun.at} title={formatDateTime(lastRun.at)}>
                  {formatRunTime(lastRun.at, locale)}
                </time>
              ) : null}
              <RunStatus state={lastState} />
            </span>
            {lastRun && lastState === "failed" ? (
              <span>{failureReason(lastRun.error_code, t)}</span>
            ) : null}
            {follow}
          </dd>
        </div>
      </dl>
    </Panel>
  );
}

/**
 * Delete confirmation. The conversation stays: it is the record of what the
 * schedule did. Keep it has the focus.
 */
function DeleteDialog({
  name,
  pendingApproval,
  busy,
  onKeep,
  onDelete,
}: {
  readonly name: string;
  readonly pendingApproval: boolean;
  readonly busy: boolean;
  readonly onKeep: () => void;
  readonly onDelete: () => void;
}) {
  const { t } = useI18n();
  const body = t("schedules.delete.body");
  return (
    <ConfirmDialog
      eyebrow={t("schedules.delete.eyebrow")}
      title={t("schedules.delete.title", { name })}
      description={pendingApproval ? `${body} ${t("schedules.delete.pending")}` : body}
      onClose={onKeep}
      actions={
        <div className="schedule-dialog__actions">
          <Button variant="secondary" size="sm" data-autofocus="" onClick={onKeep}>
            {t("schedules.delete.keep")}
          </Button>
          <Button variant="danger" size="sm" disabled={busy} onClick={onDelete}>
            {t("schedules.delete.confirm")}
          </Button>
        </div>
      }
    >
      {null}
    </ConfirmDialog>
  );
}

function RecentRun({ run }: { readonly run: AgentScheduleRunSchema }) {
  const { t, tp, locale } = useScheduleCopy();
  const { formatDateTime } = useI18n();
  return (
    <li className="schedule-run">
      <time dateTime={run.at} title={formatDateTime(run.at)}>
        {formatRunTime(run.at, locale)}
      </time>
      <RunStatus state={runState(run.status)} />
      {run.manual ? <span className="schedule-muted">{t("schedules.detail.manual")}</span> : null}
      {run.merged_count > 0 ? (
        <span className="schedule-muted">{tp("schedules.detail.merged", run.merged_count)}</span>
      ) : null}
      {run.conversation_id !== null ? (
        <Link className="schedule-link" to={`/chat/${run.conversation_id}#entry-${run.entry_id}`}>
          {t("schedules.detail.viewRun")}
        </Link>
      ) : null}
    </li>
  );
}
