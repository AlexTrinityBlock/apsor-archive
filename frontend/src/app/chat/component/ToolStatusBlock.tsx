import type { AgentToolStatusSchema } from "../../generated-apis-types/schemas";
import { useI18n, type Translate, type TranslationKey } from "../../i18n";
import { toolStatusLines, type ToolStatusLine } from "../tool-status";

const GROUP_KEYS: Readonly<Record<string, TranslationKey>> = {
  web_access: "chat.toolStatus.group.web_access",
  librarian_memory: "chat.toolStatus.group.librarian_memory",
  other_tools: "chat.toolStatus.group.other_tools",
};

const REASON_KEYS: Readonly<Record<string, TranslationKey>> = {
  no_provider: "chat.toolStatus.reason.no_provider",
  disabled_for_account: "chat.toolStatus.reason.disabled_for_account",
  allowance_exhausted: "chat.toolStatus.reason.allowance_exhausted",
  not_allowed: "chat.toolStatus.reason.not_allowed",
  no_librarian: "chat.toolStatus.reason.no_librarian",
};

function groupLabel(line: ToolStatusLine, t: Translate): string {
  if (line.group === "web_access" && line.partial) {
    return t("chat.toolStatus.group.web_access_partial");
  }
  const key = GROUP_KEYS[line.group];
  return key ? t(key) : t("chat.toolStatus.group.other_tools");
}

function reasonLabel(reason: string, t: Translate): string {
  const key = REASON_KEYS[reason];
  return key ? t(key) : t("chat.toolStatus.reason.unknown", { code: reason });
}

/**
 * The withheld-tool report one assistant step was sent, for honest review.
 *
 * Rendered only when something was switched off. Closed, it names the
 * capabilities that were off; open, it explains each in plain language and
 * shows the exact injected element and the whole trailing status message in
 * full, never clipped. Tool names and the injected text are shown verbatim.
 */
export function ToolStatusBlock({
  status,
}: {
  readonly status: AgentToolStatusSchema | null | undefined;
}) {
  const { t } = useI18n();
  if (!status || status.withheld.length === 0) {
    return null;
  }
  const lines = toolStatusLines(status);
  const capabilities = lines.map((line) => groupLabel(line, t)).join(" · ");
  return (
    <details className="chat-diagnostics chat-tool-status">
      <summary>{t("chat.toolStatus.summaryOff", { capabilities })}</summary>
      <div className="chat-tool-status__body">
        <p className="chat-tool-status__hint">{t("chat.toolStatus.hint")}</p>
        <ul className="chat-diagnostics__list">
          {lines.map((line) => {
            const capability = groupLabel(line, t);
            const single = line.reasons.length === 1;
            return line.reasons.map(({ reason, tools }) => (
              <li key={`${line.group}:${reason}`}>
                {single && line.group === "web_access" && !line.partial
                  ? t("chat.toolStatus.line", {
                      capability,
                      reason: reasonLabel(reason, t),
                    })
                  : t("chat.toolStatus.lineTools", {
                      capability,
                      reason: reasonLabel(reason, t),
                      tools: tools.join(", "),
                    })}
              </li>
            ));
          })}
        </ul>
        {status.format === "unavailable_tool_names" ? (
          <p className="chat-tool-status__hint">{t("chat.toolStatus.legacy")}</p>
        ) : null}
        <p className="chat-tool-status__label">{t("chat.toolStatus.injected")}</p>
        <pre className="chat-tool-status__code">{status.injected}</pre>
        <p className="chat-tool-status__label">{t("chat.toolStatus.fullStatus")}</p>
        <pre className="chat-tool-status__code">{status.agent_status}</pre>
      </div>
    </details>
  );
}
