import { useRef } from "react";

import { Icon } from "../../../component/Icon";
import {
  TextCopyButton,
  ToolArgumentsCopy,
} from "../../../chat/component/ToolFullRecord";
import { ProviderErrorBlock } from "../../../chat/component/ProviderErrorBlock";
import {
  failureHintKey,
  isFailureCategory,
  readProviderErrorDetails,
} from "../../../chat/provider-error";
import { fullValueText } from "../../../chat/tool-raw";
import { useI18n, type TranslationKey } from "../../../i18n";
import { textField } from "../../trace";
import type { PanelProps } from "./common";

const SUGGESTION_KEYS: Readonly<Record<string, TranslationKey>> = {
  invalid_tool_arguments: "chat.panels.error.suggestionInvalidArguments",
  memory_confirmation_required: "chat.panels.error.suggestionConfirmation",
  tool_unavailable: "chat.panels.error.suggestionUnavailable",
  tool_execution_failed: "chat.panels.error.suggestionExecution",
  file_not_found: "chat.panels.error.suggestionFileMissing",
  memory_not_found: "chat.panels.error.suggestionMemoryMissing",
  invalid_chunk_window: "chat.panels.error.suggestionChunkWindow",
  output_limit: "chat.panels.error.suggestionOutputLimit",
};

function suggestionFor(code: string | null, t: (key: TranslationKey) => string): string {
  if (!code) {
    return t("chat.panels.error.suggestionNoCode");
  }
  return (
    SUGGESTION_KEYS[code]
      ? t(SUGGESTION_KEYS[code])
      : t("chat.panels.error.suggestionGeneric")
  );
}

/** A repair bench for any failed or unstructured tool result. */
export function ToolErrorPanel({ item }: PanelProps) {
  const { t } = useI18n();
  // An assistant failure has no tool; a tool failure always carries one.
  const isRunFailure = item.kind === "error" && item.tool === null;
  const code = item.errorCode ?? textField(item.data, "code");
  const detail =
    item.detail ??
    textField(item.data, "detail") ??
    textField(item.data, "message") ??
    t(
      isRunFailure
        ? "chat.panels.error.runDetailFallback"
        : "chat.panels.error.detailFallback",
    );
  // A provider failure is not a tool call: its advice is the category hint,
  // and its evidence is the provider's own error, never tool repair advice.
  const provider = isRunFailure
    ? readProviderErrorDetails(item.data?.provider)
    : null;
  let suggestion: string | null = suggestionFor(code, t);
  if (isRunFailure) {
    suggestion = isFailureCategory(code) ? t(failureHintKey(code)) : null;
  }
  const argumentEntries = item.arguments ? Object.entries(item.arguments) : [];
  const detailRef = useRef<HTMLParagraphElement>(null);
  const argumentsRef = useRef<HTMLDListElement>(null);

  return (
    <div className="pi-repair">
      <div className="pi-repair__lamp" aria-hidden="true">
        <span />
      </div>
      <header className="pi-repair__head">
        <span className="pi-repair__mark" aria-hidden="true">
          <Icon name="info" size={18} />
        </span>
        <div>
          <p className="eyebrow">
            {t(
              isRunFailure
                ? "chat.panels.error.runEyebrow"
                : "chat.panels.error.eyebrow",
            )}
          </p>
          <strong>{code ?? "unstructured_error"}</strong>
        </div>
        <TextCopyButton
          value={detail}
          label={t("chat.fullRecord.copyError")}
          target={detailRef}
        />
      </header>

      <p ref={detailRef} className="pi-repair__detail">
        {detail}
      </p>

      {suggestion !== null ? (
        <section className="pi-repair__section">
          <p className="eyebrow">{t("chat.panels.error.nextStep")}</p>
          <p>{suggestion}</p>
        </section>
      ) : null}

      {provider !== null ? (
        <section className="pi-repair__section">
          <ProviderErrorBlock details={provider} />
        </section>
      ) : null}

      {argumentEntries.length > 0 ? (
        <section className="pi-repair__section">
          <div className="pi-repair__section-head">
            <p className="eyebrow">
              {t("chat.panels.error.argumentsReceived")}
            </p>
            {item.arguments ? (
              <ToolArgumentsCopy args={item.arguments} target={argumentsRef} />
            ) : null}
          </div>
          <dl ref={argumentsRef} className="pi-repair__args">
            {argumentEntries.map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{fullValueText(value)}</dd>
              </div>
            ))}
          </dl>
        </section>
      ) : null}

      <p className="pi-repair__note">
        {t(
          isRunFailure ? "chat.panels.error.runNote" : "chat.panels.error.note",
        )}
      </p>
    </div>
  );
}
