import { useState } from "react";
import { Link } from "react-router-dom";

import { Button } from "../component/Button";
import { EmptyState } from "../component/EmptyState";
import { Icon } from "../component/Icon";
import { PageHeader } from "../component/PageHeader";
import { QueryState } from "../component/QueryState";
import { useListMcpServers } from "../generated-apis-types/mcp/mcp";
import type { McpServerSchema } from "../generated-apis-types/schemas";
import { useI18n } from "../i18n";
import { EnableSwitch } from "./component/EnableSwitch";
import { HealthPill } from "./component/HealthPill";
import { ServerDialog } from "./component/ServerDialog";
import { useServerToggle } from "./hook/useServerToggle";
import { serverHealth } from "./mcp-rules";
import "./mcp.css";

/**
 * The MCP Library: the account's own remote MCP servers, one row each. Tool
 * permissions live on the server page so this list stays a summary.
 */
export function McpLibraryPage() {
  const { t } = useI18n();
  const query = useListMcpServers();
  const [adding, setAdding] = useState(false);
  const servers = query.data?.resources ?? [];

  const addButton = (
    <Button variant="primary" size="sm" className="mcp-add" onClick={() => setAdding(true)}>
      <Icon name="plus" size={14} />
      {t("mcp.page.add")}
    </Button>
  );

  return (
    <div className="content-container mcp-page">
      <PageHeader
        eyebrow={t("mcp.page.eyebrow")}
        title={t("mcp.page.title")}
        description={t("mcp.page.description")}
        actions={servers.length > 0 ? addButton : undefined}
      />
      <QueryState
        loading={query.isPending}
        error={query.error}
        loadingLabel={t("mcp.page.loading")}
        empty={servers.length === 0}
        emptyState={
          <EmptyState
            icon="workshopDoor"
            title={t("mcp.empty.title")}
            description={t("mcp.empty.description")}
            action={addButton}
            aside={<span className="mcp-muted">{t("mcp.empty.aside")}</span>}
          />
        }
      >
        <ul className="mcp-list" aria-label={t("mcp.page.listLabel")}>
          {servers.map((server) => (
            <ServerRow key={server.id} server={server} />
          ))}
        </ul>
      </QueryState>
      {adding ? <ServerDialog onClose={() => setAdding(false)} /> : null}
    </div>
  );
}

function ServerRow({ server }: { readonly server: McpServerSchema }) {
  const { t, formatNumber, formatRelative, formatDateTime } = useI18n();
  const { toggle, pending } = useServerToggle();
  const health = serverHealth(server);
  const count = server.tool_count;
  return (
    <li className={`mcp-row${server.enabled ? "" : " is-off"}`}>
      <Link
        to={`/mcp/${server.id}`}
        className="mcp-row__link"
        aria-label={t("mcp.row.open", { name: server.display_name })}
      >
        <span className="mcp-row__name">{server.display_name}</span>
        <span className="mcp-row__meta">
          <span className="mcp-row__url">{server.display_url}</span>
          <span>
            {t(count === 1 ? "mcp.row.toolCountOne" : "mcp.row.toolCountOther", {
              count: formatNumber(count),
            })}
          </span>
          {server.last_tested_at ? (
            <time dateTime={server.last_tested_at} title={formatDateTime(server.last_tested_at)}>
              {t("mcp.row.checked", { time: formatRelative(server.last_tested_at) })}
            </time>
          ) : (
            <span>{t("mcp.row.neverChecked")}</span>
          )}
        </span>
        <span className="mcp-row__status">
          <HealthPill health={health} errorCode={server.last_error_code} />
          {server.pending_count > 0 ? (
            <span className="mcp-row__pending">
              {t(server.pending_count === 1 ? "mcp.row.pendingOne" : "mcp.row.pendingOther", {
                count: formatNumber(server.pending_count),
              })}
            </span>
          ) : null}
        </span>
        <Icon name="chevron-right" size={16} className="mcp-row__chevron" />
      </Link>
      <EnableSwitch
        checked={server.enabled}
        disabled={pending}
        label={t("mcp.row.enable", { name: server.display_name })}
        onChange={(enabled) => void toggle(server, enabled)}
      />
    </li>
  );
}
