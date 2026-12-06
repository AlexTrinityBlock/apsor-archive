import { useId, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";

import { Button } from "../Button";
import { ConfirmDialog } from "../ConfirmDialog";
import { Icon } from "../Icon";
import { MemoryReferenceCopy } from "./MemoryReferenceCopy";
import { useToast } from "../Toast";
import type { MemorySaveSchema } from "../../generated-apis-types/schemas";
import { useSaveMemory } from "../../generated-apis-types/memories/memories";
import { useApiErrorMessage, useI18n } from "../../i18n";
import { libraryMemoryUrl } from "../../../lib/library-url";
import {
  MEMORY_CONTENT_LIMIT,
  MEMORY_CONTENT_WARNING,
  invalidateAfterMemorySave,
  memorySaveReceipt,
  nowLocalInput,
  parseSupersedes,
  savedMemoryMessage,
} from "./write-memory";
import "./memory-shared.css";

interface WriteMemoryDialogProps {
  /** Pre-filled supersede ids as field text, for example `"12, 14"`. */
  readonly initialSupersedes?: string;
  /**
   * `stay` closes the dialog and offers the new record from the toast, so the
   * Timeline keeps its place; `open` follows the new record into the reader.
   */
  readonly afterSave: "stay" | "open";
  readonly onClose: () => void;
}

/**
 * Write one memory: required content, an optional occurred-at time (default
 * now), and optional earlier memory ids to supersede. Saving records the
 * memory with source `manual`; listed memories become deprecated. The draft is
 * protected from an accidental Escape or backdrop click.
 */
export function WriteMemoryDialog({
  initialSupersedes = "",
  afterSave,
  onClose,
}: WriteMemoryDialogProps) {
  const { t, tp, formatNumber } = useI18n();
  const apiErrorMessage = useApiErrorMessage();
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const saveMemory = useSaveMemory();
  const formId = useId();
  const contentId = useId();
  const occurredId = useId();
  const supersedesId = useId();

  const [content, setContent] = useState("");
  const [occurredAt, setOccurredAt] = useState(nowLocalInput);
  const [supersedes, setSupersedes] = useState(initialSupersedes);
  const [contentError, setContentError] = useState<string | null>(null);
  const [occurredError, setOccurredError] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  const pending = saveMemory.isPending;
  const parsedSupersedes = parseSupersedes(supersedes, t);
  const supersedesIssue =
    supersedes.trim().length > 0 ? parsedSupersedes.error : null;
  const nearContentLimit = content.length >= MEMORY_CONTENT_WARNING;
  const contentDescribedBy = [
    `${contentId}-help`,
    `${contentId}-count`,
    contentError ? `${contentId}-error` : null,
  ]
    .filter(Boolean)
    .join(" ");

  const requestClose = () => {
    if (pending) {
      return;
    }
    const dirty =
      content.trim().length > 0 || supersedes.trim() !== initialSupersedes.trim();
    if (dirty && !window.confirm(t("memory.writeDialog.discardConfirm"))) {
      return;
    }
    onClose();
  };

  const handleSaved = (result: MemorySaveSchema) => {
    invalidateAfterMemorySave(queryClient);
    const memoryId = result.memory.memory_id;
    const message = savedMemoryMessage(t, tp, memoryId, result.deprecated.length);
    const openSaved = () =>
      navigate(libraryMemoryUrl(memoryId), { state: memorySaveReceipt(result) });
    onClose();
    if (afterSave === "open") {
      toast.success(message);
      openSaved();
      return;
    }
    toast.success(message, {
      action: { label: t("memory.writeDialog.openSaved"), onAction: openSaved },
    });
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const cleaned = content.trim();
    let valid = true;

    if (cleaned.length === 0) {
      setContentError(t("memory.writeDialog.contentRequired"));
      valid = false;
    } else if (cleaned.length > MEMORY_CONTENT_LIMIT) {
      setContentError(t("memory.writeDialog.contentTooLong"));
      valid = false;
    } else {
      setContentError(null);
    }

    const occurred = occurredAt.length > 0 ? new Date(occurredAt) : null;
    if (occurred && Number.isNaN(occurred.getTime())) {
      setOccurredError(t("memory.writeDialog.occurredInvalid"));
      valid = false;
    } else {
      setOccurredError(null);
    }

    if (!valid || parsedSupersedes.error) {
      return;
    }

    setFailure(null);
    saveMemory.mutate(
      {
        data: {
          content: cleaned,
          supersedes: parsedSupersedes.ids,
          occurred_at: occurred ? occurred.toISOString() : null,
          source: "manual",
        },
      },
      {
        onSuccess: handleSaved,
        onError: (error) => {
          const detail = apiErrorMessage(error, "memory.common.genericError");
          setFailure(detail);
          toast.error(t("memory.writeDialog.saveFailed", { detail }));
        },
      },
    );
  };

  return (
    <ConfirmDialog
      size="md"
      eyebrow={t("memory.writeDialog.eyebrow")}
      title={t("memory.writeDialog.title")}
      description={t("memory.writeDialog.description")}
      onClose={requestClose}
      actions={
        <>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={requestClose}
            disabled={pending}
          >
            {t("memory.common.cancel")}
          </Button>
          <Button
            type="submit"
            form={formId}
            variant="primary"
            size="sm"
            disabled={pending}
          >
            <Icon name="leaf" size={14} />
            {pending
              ? t("memory.writeDialog.saving")
              : t("memory.writeDialog.save")}
          </Button>
        </>
      }
    >
      <form
        id={formId}
        className="memory-action-form memory-write"
        onSubmit={handleSubmit}
        noValidate
      >
        <div className="field">
          <label className="field-label" htmlFor={contentId}>
            {t("memory.writeDialog.contentLabel")}{" "}
            <small className="memory-write__hint">
              {t("memory.writeDialog.contentHint")}
            </small>
          </label>
          <textarea
            id={contentId}
            className="textarea memory-write__content"
            value={content}
            onChange={(event) => {
              const next = event.target.value;
              setContent(next);
              if (contentError && next.trim().length > 0) {
                setContentError(null);
              }
            }}
            rows={9}
            maxLength={MEMORY_CONTENT_LIMIT}
            aria-required="true"
            data-autofocus
            disabled={pending}
            placeholder={t("memory.writeDialog.contentPlaceholder")}
            aria-invalid={contentError !== null}
            aria-describedby={contentDescribedBy}
          />
          <div className="memory-write__footer">
            <span className="field-help" id={`${contentId}-help`}>
              {t("memory.writeDialog.contentHelp")}
            </span>
            <span
              className={
                nearContentLimit
                  ? "memory-write__count is-near-limit"
                  : "memory-write__count"
              }
              id={`${contentId}-count`}
            >
              {t("memory.writeDialog.contentCount", {
                count: formatNumber(content.length),
              })}
            </span>
          </div>
          {contentError ? (
            <p className="field-error" id={`${contentId}-error`} role="alert">
              {contentError}
            </p>
          ) : null}
        </div>

        <div className="memory-write__grid">
          <div className="field">
            <label className="field-label" htmlFor={occurredId}>
              {t("memory.writeDialog.occurredLabel")}{" "}
              <small className="memory-write__hint">
                {t("memory.writeDialog.occurredHint")}
              </small>
            </label>
            <input
              id={occurredId}
              className="input"
              type="datetime-local"
              value={occurredAt}
              disabled={pending}
              onChange={(event) => {
                setOccurredAt(event.target.value);
                if (occurredError) {
                  setOccurredError(null);
                }
              }}
              aria-invalid={occurredError !== null}
              aria-describedby={occurredError ? `${occurredId}-error` : undefined}
            />
            {occurredError ? (
              <p className="field-error" id={`${occurredId}-error`} role="alert">
                {occurredError}
              </p>
            ) : null}
          </div>

          <div className="field">
            <label className="field-label" htmlFor={supersedesId}>
              {t("memory.writeDialog.supersedesLabel")}{" "}
              <small className="memory-write__hint">
                {t("memory.writeDialog.supersedesHint")}
              </small>
            </label>
            <input
              id={supersedesId}
              className="input"
              type="text"
              inputMode="numeric"
              value={supersedes}
              disabled={pending}
              onChange={(event) => setSupersedes(event.target.value)}
              placeholder={t("memory.writeDialog.supersedesPlaceholder")}
              aria-invalid={supersedesIssue !== null}
              aria-describedby={
                supersedesIssue
                  ? `${supersedesId}-help ${supersedesId}-error`
                  : `${supersedesId}-help`
              }
            />
            <span className="field-help" id={`${supersedesId}-help`}>
              {t("memory.writeDialog.supersedesHelp")}
            </span>
            {supersedesIssue ? (
              <p className="field-error" id={`${supersedesId}-error`} role="alert">
                {supersedesIssue}
              </p>
            ) : null}
          </div>
        </div>

        {parsedSupersedes.ids.length > 0 ? (
          <div className="memory-write__deprecations">
            <p>{t("memory.writeDialog.deprecationsNote")}</p>
            <ul aria-label={t("memory.writeDialog.deprecationsLabel")}>
              {parsedSupersedes.ids.map((id) => (
                <li key={id}>
                  <span>{t("memory.common.crystal", { id })}</span>
                  <MemoryReferenceCopy memoryId={id} />
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {failure ? (
          <p className="memory-action-form__error" role="alert">
            <Icon name="info" size={14} />
            {failure}
          </p>
        ) : null}
      </form>
    </ConfirmDialog>
  );
}
