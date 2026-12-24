import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { Button } from "../../component/Button";
import { ConfirmDialog } from "../../component/ConfirmDialog";
import { useToast } from "../../component/Toast";
import {
  useCreateAgentSchedule,
  useUpdateAgentSchedule,
} from "../../generated-apis-types/agent/agent";
import type { AgentScheduleSchema } from "../../generated-apis-types/schemas";
import { translateApiError, useI18n } from "../../i18n";
import { useInstructionLimit } from "../hook/useInstructionLimit";
import { useScheduleCopy } from "../hook/useScheduleCopy";
import { useStoreSchedule } from "../hook/useStoreSchedule";
import {
  costWarningMinutes,
  draftFromSchedule,
  draftPayload,
  firstInvalidField,
  isDraftDirty,
  needsCostConfirm,
  newDraft,
  runsPerDay,
  updatePayload,
  validateDraft,
  type DraftErrors,
  type DraftField,
  type InstructionLimit,
  type ScheduleDraft,
} from "../schedule-rules";
import { formatRunTime } from "../schedule-text";
import { ScheduleFields, fieldId } from "./ScheduleFields";

type Step = "form" | "discard" | "cost";

interface ScheduleDialogProps {
  /** The schedule being edited; omit to create one. */
  readonly schedule?: AgentScheduleSchema;
  readonly onClose: () => void;
}

/**
 * Create or edit one schedule. One dialog at a time: the "Discard changes?"
 * and "Run every N minutes?" questions replace the form and hand back to it,
 * so Escape and focus never belong to two dialogs. The draft stays here
 * across those steps and across a failed save.
 */
export function ScheduleDialog({ schedule, onClose }: ScheduleDialogProps) {
  const { t, locale, browserZone } = useScheduleCopy();
  const { formatNumber } = useI18n();
  const toast = useToast();
  const navigate = useNavigate();
  const store = useStoreSchedule();
  const create = useCreateAgentSchedule();
  const update = useUpdateAgentSchedule();
  const saving = create.isPending || update.isPending;
  const limit: InstructionLimit = {
    max: useInstructionLimit(),
    saved: schedule?.instruction ?? null,
  };

  const [now] = useState(() => new Date());
  const [initial] = useState<ScheduleDraft>(() =>
    schedule ? draftFromSchedule(schedule, now) : newDraft(now, browserZone),
  );
  const [draft, setDraft] = useState<ScheduleDraft>(initial);
  const [shown, setShown] = useState<DraftErrors>({});
  const [submitted, setSubmitted] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);
  const [step, setStep] = useState<Step>("form");
  // The field the form focuses when it (re)opens: Name first, Every after "Change interval".
  const [focusField, setFocusField] = useState<DraftField | null>("name");

  // A one-time run that has passed is an error only when its time is new: a
  // schedule that is off (it may have run), or one whose date and time are
  // unchanged (the worker may be about to fire it), keeps its other fields
  // editable.
  const checkTime = (value: ScheduleDraft) => {
    if (!schedule) {
      return new Date();
    }
    const saved = draftFromSchedule(schedule, new Date());
    const unchanged =
      value.preset === saved.preset &&
      value.date === saved.date &&
      value.time === saved.time &&
      value.timeZone === saved.timeZone;
    return !schedule.enabled || unchanged ? undefined : new Date();
  };

  const change = (next: ScheduleDraft) => {
    setDraft(next);
    // A field's error clears as soon as it is fixed; a new one waits for blur or submit.
    const current = validateDraft(next, checkTime(next), limit);
    setShown((errors) => {
      const kept: DraftErrors = {};
      for (const field of Object.keys(errors) as DraftField[]) {
        if (current[field] !== undefined) {
          kept[field] = current[field];
        }
      }
      return kept;
    });
  };

  const blur = (field: DraftField) => {
    const error = validateDraft(draft, checkTime(draft), limit)[field];
    setSubmitted(false);
    setShown((errors) => {
      const next = { ...errors };
      if (error === undefined) {
        delete next[field];
      } else {
        next[field] = error;
      }
      return next;
    });
  };

  const dismiss = () => {
    if (saving) {
      return;
    }
    if (step === "form" && isDraftDirty(draft, initial)) {
      setStep("discard");
      return;
    }
    onClose();
  };

  const save = async () => {
    setServerError(null);
    try {
      const saved = schedule
        ? await update.mutateAsync({
            scheduleId: schedule.id,
            data: updatePayload(draft, locale, schedule),
          })
        : await create.mutateAsync({ data: draftPayload(draft, locale) });
      await store(saved);
      onClose();
      if (schedule) {
        toast.success(t("schedules.form.saved"));
        return;
      }
      toast.success(
        t("schedules.form.created", {
          name: saved.name,
          time: saved.next_run_at ? formatRunTime(saved.next_run_at, locale) : "—",
        }),
      );
      navigate(`/schedules/${saved.id}`);
    } catch (error) {
      // The form keeps every value; the notice above the actions says why.
      setServerError(translateApiError(error, t));
      setFocusField(null);
      setStep("form");
    }
  };

  const submit = () => {
    const errors = validateDraft(draft, checkTime(draft), limit);
    const first = firstInvalidField(errors);
    if (first !== null) {
      setShown(errors);
      setSubmitted(true);
      document.getElementById(fieldId(first))?.focus();
      return;
    }
    if (needsCostConfirm(draft, schedule ?? null)) {
      setStep("cost");
      return;
    }
    void save();
  };

  if (step === "discard") {
    return (
      <ConfirmDialog
        eyebrow={t("schedules.form.discardEyebrow")}
        title={t("schedules.form.discardTitle")}
        onClose={() => setStep("form")}
        actions={
          <div className="schedule-dialog__actions">
            <Button variant="danger" size="sm" onClick={onClose}>
              {t("schedules.form.discardConfirm")}
            </Button>
            <Button
              variant="primary"
              size="sm"
              data-autofocus=""
              onClick={() => {
                setFocusField(null);
                setStep("form");
              }}
            >
              {t("schedules.form.keepEditing")}
            </Button>
          </div>
        }
      >
        {null}
      </ConfirmDialog>
    );
  }

  if (step === "cost") {
    const minutes = costWarningMinutes(draft) ?? 0;
    return (
      <ConfirmDialog
        eyebrow={t("schedules.cost.eyebrow")}
        title={t("schedules.cost.title", { n: minutes })}
        description={t("schedules.cost.body", { count: formatNumber(runsPerDay(minutes)) })}
        onClose={() => {
          setFocusField("every");
          setStep("form");
        }}
        actions={
          <div className="schedule-dialog__actions">
            <Button
              variant="secondary"
              size="sm"
              disabled={saving}
              onClick={() => {
                setFocusField("every");
                setStep("form");
              }}
            >
              {t("schedules.cost.change")}
            </Button>
            <Button variant="primary" size="sm" disabled={saving} onClick={() => void save()}>
              {saving ? t("schedules.form.saving") : t("schedules.cost.confirm")}
            </Button>
          </div>
        }
      >
        {null}
      </ConfirmDialog>
    );
  }

  const submitLabel = schedule ? t("schedules.form.save") : t("schedules.form.create");
  return (
    <ConfirmDialog
      size="md"
      eyebrow={t("schedules.page.title")}
      title={
        schedule
          ? t("schedules.form.editTitle", { name: schedule.name })
          : t("schedules.form.createTitle")
      }
      onClose={dismiss}
      actions={
        <div className="schedule-dialog__actions">
          <Button variant="ghost" size="sm" disabled={saving} onClick={dismiss}>
            {t("schedules.form.cancel")}
          </Button>
          <Button variant="primary" size="sm" disabled={saving} onClick={submit}>
            {saving ? t("schedules.form.saving") : submitLabel}
          </Button>
        </div>
      }
    >
      <form
        className="schedule-form"
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        <ScheduleFields
          draft={draft}
          errors={shown}
          alert={submitted}
          now={now}
          limit={limit}
          focusField={focusField}
          onChange={change}
          onBlur={blur}
        />
        {serverError ? (
          <p className="schedule-dialog__error" role="alert">
            {serverError}
          </p>
        ) : null}
      </form>
    </ConfirmDialog>
  );
}
