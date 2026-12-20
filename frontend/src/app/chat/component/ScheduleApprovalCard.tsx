import { useState, type ReactNode } from "react";

import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import type { AgentApprovalSchema } from "../../generated-apis-types/schemas";
import { GrantList } from "../../schedules/component/GrantList";
import type { ScheduleGrant } from "../../schedules/schedule-rules";
import { formatRunTime, recurrenceText } from "../../schedules/schedule-text";
import { readScheduleRequest, type ScheduleSide } from "../schedule-approval";
import {
  ApprovalBadge,
  ApprovalNotice,
  blockedButtonProps,
  isApprovalExpired,
} from "./ApprovalState";

interface ScheduleApprovalCardProps {
  readonly approval: AgentApprovalSchema;
  readonly disabled: boolean;
  readonly archived: boolean;
  readonly onResolve: (decision: "approve" | "reject", grants?: readonly ScheduleGrant[]) => void;
}

type Row = "name" | "instruction" | "repeats" | "zone" | "state" | "next";
const ROWS: readonly Row[] = ["name", "instruction", "repeats", "zone", "state", "next"];

/**
 * The agent asks to create or change a schedule and to let its runs take
 * some Google actions without asking: the whole schedule as it would be
 * (an update shows each changed field as before and after), then the
 * actions, all ticked as asked. One Approve applies the schedule with
 * exactly the ticked actions; Decline applies nothing. One column always.
 */
export function ScheduleApprovalCard({
  approval,
  disabled,
  archived,
  onResolve,
}: ScheduleApprovalCardProps) {
  const { t, tp, locale } = useI18n();
  const request = readScheduleRequest(approval);
  const [grants, setGrants] = useState<readonly ScheduleGrant[]>(request?.requested ?? []);
  const expired = isApprovalExpired(approval);
  const blocked = disabled || archived || expired || request === null;
  const name = request?.after.name ?? "";
  const title =
    request?.action === "update"
      ? t("chat.approval.schedule.updateTitle", { name })
      : t("chat.approval.schedule.createTitle", { name });

  const value = (side: ScheduleSide, row: Row): string => {
    switch (row) {
      case "name":
        return side.name;
      case "instruction":
        return side.instruction;
      case "repeats":
        return recurrenceText(side, { t, tp, locale });
      case "zone":
        return side.timeZone;
      case "state":
        return side.enabled ? t("chat.approval.schedule.on") : t("chat.approval.schedule.paused");
      case "next":
        return side.nextRunAt
          ? formatRunTime(side.nextRunAt, locale, side.timeZone)
          : t("chat.approval.schedule.none");
    }
  };
  const label: Record<Row, string> = {
    name: t("chat.approval.schedule.name"),
    instruction: t("chat.approval.schedule.instruction"),
    repeats: t("chat.approval.schedule.repeats"),
    zone: t("chat.approval.schedule.zone"),
    state: t("chat.approval.schedule.state"),
    next: t("chat.approval.schedule.next"),
  };

  return (
    <article
      className={`chat-result chat-tool-step chat-approval chat-approval--schedule${expired ? " chat-approval--expired" : ""}`}
      role="group"
      aria-label={t("chat.approval.schedule.aria")}
    >
      <header className="chat-result__head chat-tool-step__head">
        <span className="chat-result__mark" aria-hidden="true">
          <Icon name="clock" size={15} />
        </span>
        <div className="chat-result__heading">
          <p className="eyebrow">{t("chat.approval.schedule.eyebrow")}</p>
          <h3>{title}</h3>
        </div>
        <span className="chat-tool-step__badges">
          <ApprovalBadge approval={approval} />
        </span>
      </header>

      {request ? (
        <div className="chat-google">
          <dl className="chat-google__fields chat-google__diff">
            {ROWS.map((row) => {
              const next = value(request.after, row);
              const current = request.before ? value(request.before, row) : null;
              return (
                <Field key={row} label={label[row]}>
                  {current !== null && current !== next ? (
                    <>
                      <span className="chat-google__change">
                        <span className="chat-google__tag">
                          {t("chat.approval.google.current")}
                        </span>
                        <del>{current}</del>
                      </span>
                      <span className="chat-google__change is-new">
                        <span className="chat-google__tag">{t("chat.approval.google.new")}</span>
                        <ins>{next}</ins>
                        <span className="visually-hidden">
                          {t("chat.approval.google.changed")}
                        </span>
                      </span>
                    </>
                  ) : (
                    <span className={row === "instruction" ? "chat-schedule__text" : undefined}>
                      {next}
                    </span>
                  )}
                </Field>
              );
            })}
          </dl>
        </div>
      ) : null}

      <p className="chat-approval__label">{t("chat.approval.schedule.permissions")}</p>
      <p className="chat-approval__count">
        {t("chat.approval.schedule.permissionsIntro", { name })}
      </p>
      <GrantList
        value={grants}
        onChange={(next) => setGrants(next)}
        disabled={disabled || archived || expired}
      />

      <ApprovalNotice approval={approval} archived={archived} />
      <footer className="chat-approval__actions">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => onResolve("reject")}
          disabled={disabled || archived || expired}
          {...blockedButtonProps(approval, disabled || archived || expired)}
          aria-label={t("chat.approval.schedule.rejectAria", { id: approval.id })}
        >
          <Icon name="close" size={14} />
          {t("chat.approval.reject")}
        </Button>
        <Button
          variant="primary"
          size="sm"
          onClick={() => onResolve("approve", grants)}
          disabled={blocked}
          {...blockedButtonProps(approval, blocked)}
          aria-label={t("chat.approval.schedule.approveAria", { id: approval.id })}
        >
          <Icon name="check" size={14} />
          {t("chat.approval.schedule.approve")}
        </Button>
      </footer>
    </article>
  );
}

function Field({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}
