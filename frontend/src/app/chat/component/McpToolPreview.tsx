import { Link } from "react-router-dom";

import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import {
  mcpServerPath,
  type McpCallPreview,
  type McpListPreview,
  type McpListServer,
} from "../mcp-preview";

const VISIBLE_TEXT_LIMIT = 320;

function clipText(value: string, limit: number): string {
  const trimmed = value.trim();
  return trimmed.length > limit
    ? `${trimmed.slice(0, limit - 1).trimEnd()}…`
    : trimmed;
}

/** The person's own action: approve new or changed tools in the MCP Library. */
function PendingNotice({
  serverName,
  serverId,
  names,
  count,
}: {
  readonly serverName: string;
  readonly serverId: number | null;
  readonly names: readonly string[];
  readonly count: number;
}) {
  const { t, formatNumber } = useI18n();
  return (
    <p className="chat-mcp__pending" role="note">
      <Icon name="info" size={13} />
      <span>
        {t(count === 1 ? "chat.mcp.pendingOne" : "chat.mcp.pendingOther", {
          server: serverName,
          count: formatNumber(count),
        })}{" "}
        {names.length > 0 ? (
          <span className="chat-mcp__names">
            {names.map((name) => (
              <code key={name}>{name}</code>
            ))}
          </span>
        ) : null}{" "}
        <Link to={mcpServerPath(serverId)} className="chat-mcp__link">
          {t("chat.mcp.reviewInLibrary")}
        </Link>
      </span>
    </p>
  );
}

function ServerBlock({ server }: { readonly server: McpListServer }) {
  const { t, formatNumber } = useI18n();
  return (
    <li className="chat-tool-step__hit chat-mcp__server">
      <div className="chat-tool-step__hit-head">
        <strong>{server.name}</strong>
        <code className="chat-tool-step__hit-label">{server.slug}</code>
        <span className="chat-mcp__muted">
          {t(
            server.tools.length === 1
              ? "chat.mcp.toolCountOne"
              : "chat.mcp.toolCountOther",
            { count: formatNumber(server.tools.length) },
          )}
        </span>
        {server.refresh === "refreshed" ? (
          <span className="chat-mcp__muted">{t("chat.mcp.refreshed")}</span>
        ) : null}
      </div>
      {server.refresh === "failed" ? (
        <p className="chat-mcp__note">{t("chat.mcp.refreshFailed")}</p>
      ) : null}
      {server.tools.length > 0 ? (
        <p className="chat-mcp__names">
          {server.tools.map((name) => (
            <code key={name}>{name}</code>
          ))}
        </p>
      ) : null}
      {server.pendingCount > 0 ? (
        <PendingNotice
          serverName={server.name}
          serverId={server.serverId}
          names={server.pending}
          count={server.pendingCount}
        />
      ) : null}
    </li>
  );
}

export function McpListPreviewBody({
  preview,
}: {
  readonly preview: McpListPreview;
}) {
  const { t, formatNumber } = useI18n();
  return (
    <section className="chat-tool-step__preview chat-mcp">
      <p className="chat-tool-step__preview-label">
        <span>{t("chat.mcp.listLabel")}</span>
        <span>
          {t(
            preview.servers.length === 1
              ? "chat.mcp.serverCountOne"
              : "chat.mcp.serverCountOther",
            { count: formatNumber(preview.servers.length) },
          )}
        </span>
      </p>
      {preview.servers.length === 0 ? (
        <p className="chat-tool-step__text">{t("chat.mcp.noServers")}</p>
      ) : (
        <ul className="chat-tool-step__hits">
          {preview.servers.map((server) => (
            <ServerBlock key={server.slug} server={server} />
          ))}
        </ul>
      )}
    </section>
  );
}

export function McpCallPreviewBody({
  preview,
}: {
  readonly preview: McpCallPreview;
}) {
  const { t, formatNumber } = useI18n();
  const visible = clipText(preview.text, VISIBLE_TEXT_LIMIT);
  const serverName = preview.serverName ?? preview.server ?? "";
  return (
    <section className="chat-tool-step__preview chat-mcp">
      <p className="chat-tool-step__preview-label">
        <span>{t("chat.mcp.callLabel")}</span>
        {preview.server ? <code>{preview.server}</code> : null}
        {preview.tool ? <code>{preview.tool}</code> : null}
        {preview.isError && !preview.pending ? (
          <span>{t("chat.mcp.toolError")}</span>
        ) : null}
        {preview.textTruncated ? (
          <span>{t("chat.timeline.truncated")}</span>
        ) : null}
      </p>
      {preview.pending ? (
        <PendingNotice
          serverName={serverName}
          serverId={preview.serverId}
          names={preview.tool ? [preview.tool] : []}
          count={1}
        />
      ) : null}
      {visible ? <p className="chat-tool-step__text">{visible}</p> : null}
      {preview.text.trim().length > visible.length ? (
        <details className="chat-tool-step__more">
          <summary>{t("chat.timeline.fullPreview")}</summary>
          <p className="chat-tool-step__text">{preview.text}</p>
        </details>
      ) : null}
      {preview.omittedCount > 0 ? (
        <p className="chat-mcp__muted">
          {t(
            preview.omittedCount === 1
              ? "chat.mcp.omittedOne"
              : "chat.mcp.omittedOther",
            { count: formatNumber(preview.omittedCount) },
          )}
        </p>
      ) : null}
      {preview.links.length > 0 ? (
        <ul className="chat-mcp__links" aria-label={t("chat.mcp.links")}>
          {preview.links.map((link) => (
            <li key={link}>
              <code className="chat-tool-step__url">{link}</code>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
