import type { AgentToolStatusSchema } from "../../generated-apis-types/schemas";
import { useI18n, type Translate, type TranslationKey } from "../../i18n";
import { toolStatusLines, type ToolStatusLine } from "../tool-status";
import { FullTextBlock, LazyDetails } from "./ToolFullRecord";

const GROUP_KEYS: Readonly<Record<string, TranslationKey>> = {
  web_access: "chat.toolStatus.group.web_access",
  librarian_memory: "chat.toolStatus.group.librarian_memory",
  other_tools: "chat.toolStatus.group.other_tools",
  google_workspace: "chat.toolStatus.group.google_workspace",
};

const REASON_KEYS: Readonly<Record<string, TranslationKey>> = {
  no_provider: "chat.toolStatus.reason.no_provider",
  disabled_for_account: "chat.toolStatus.reason.disabled_for_account",
  allowance_exhausted: "chat.toolStatus.reason.allowance_exhausted",
  not_allowed: "chat.toolStatus.reason.not_allowed",
  no_librarian: "chat.toolStatus.reason.no_librarian",
  no_mcp_server: "chat.toolStatus.reason.no_mcp_server",
  google_not_configured: "chat.toolStatus.reason.google_not_configured",
  no_google_connection: "chat.toolStatus.reason.no_google_connection",
  google_reconnect_needed: "chat.toolStatus.reason.google_reconnect_needed",
  google_scope_missing: "chat.toolStatus.reason.google_scope_missing",
};

function groupLabel(line: ToolStatusLine, t: Translate): string {
  if (line.group === "web_access" && line.partial) {
    return t("chat.toolStatus.group.web_access_partial");
  }
  if (line.group === "google_workspace" && line.partial) {
    return t("chat.toolStatus.group.google_workspace_partial");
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
 * full, never clipped, scrollable and copyable. Tool names and the injected
 * text are shown verbatim. The body mounts only when first opened.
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
    <LazyDetails
      className="chat-diagnostics chat-tool-status"
      summary={t("chat.toolStatus.summaryOff", { capabilities })}
    >
      {() => (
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
        <FullTextBlock
          text={status.injected}
          label={t("chat.toolStatus.injected")}
          copyLabel={t("chat.toolStatus.copyInjected")}
        />
        <p className="chat-tool-status__label">{t("chat.toolStatus.fullStatus")}</p>
        <FullTextBlock
          text={status.agent_status}
          label={t("chat.toolStatus.fullStatus")}
          copyLabel={t("chat.toolStatus.copyFullStatus")}
        />
      </div>
      )}
    </LazyDetails>
  );
}
