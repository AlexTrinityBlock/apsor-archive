import { useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { Badge } from "../component/Badge";
import { Button, ButtonLink } from "../component/Button";
import { ConfirmDialog } from "../component/ConfirmDialog";
import { EmptyState } from "../component/EmptyState";
import { Icon } from "../component/Icon";
import { PageHeader } from "../component/PageHeader";
import { Panel } from "../component/Panel";
import { QueryState } from "../component/QueryState";
import { SwitchField } from "../component/SwitchField";
import { useToast } from "../component/Toast";
import {
  getGetMcpServerQueryKey,
  getListMcpServersQueryKey,
  useApproveMcpTools,
  useDeleteMcpServer,
  useGetMcpServer,
  usePatchMcpServer,
  useRefreshMcpServer,
  useSetMcpToolPermission,
} from "../generated-apis-types/mcp/mcp";
import type { McpServerDetailSchema, McpToolSchema } from "../generated-apis-types/schemas";
import { useI18n, type TranslationKey } from "../i18n";
import { HealthPill } from "./component/HealthPill";
import { McpErrorNotice, mcpErrorMessage } from "./component/McpErrorNotice";
import { PermissionControl } from "./component/PermissionControl";
import { ServerDialog } from "./component/ServerDialog";
import { ToolBadges } from "./component/ToolBadges";
import { useServerToggle } from "./hook/useServerToggle";
import {
  TOOL_FILTER_THRESHOLD,
  filterTools,
  mcpErrorCopy,
  serverHealth,
  type Permission,
} from "./mcp-rules";
import "./mcp.css";

/** One MCP server: its connection, its tools and their permissions, and Delete. */
export function McpServerPage() {
  const { t } = useI18n();
  const { serverId: rawId } = useParams<{ serverId: string }>();
  const serverId = Number.parseInt(rawId ?? "", 10);
  const valid = Number.isFinite(serverId) && serverId > 0;
  const query = useGetMcpServer(valid ? serverId : 0, { query: { enabled: valid, retry: false } });

  const back = (
    <ButtonLink to="/mcp" variant="ghost" size="sm">
      <Icon name="workshopDoor" size={14} />
      {t("mcp.detail.back")}
    </ButtonLink>
  );

  if (!valid || (query.isError && !query.data)) {
    return (
      <div className="content-container mcp-page">
        <EmptyState icon="workshopDoor" eyebrow={t("mcp.page.eyebrow")} title={t("mcp.detail.notFound")} description="" />
        {back}
      </div>
    );
  }

  return (
    <div className="content-container mcp-page">
      <QueryState loading={query.isPending} error={null} loadingLabel={t("mcp.detail.loading")}>
        {query.data ? <ServerDetail server={query.data} back={back} /> : null}
      </QueryState>
    </div>
  );
}

function ServerDetail({
  server,
  back,
}: {
  readonly server: McpServerDetailSchema;
  readonly back: ReactNode;
}) {
  const { t, formatNumber, formatRelative, formatDateTime } = useI18n();
  const toast = useToast();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState<"edit" | "key" | null>(null);
  const [deleting, setDeleting] = useState(false);
  const { toggle, pending: toggling } = useServerToggle();
  const refresh = useRefreshMcpServer();
  const patch = usePatchMcpServer();
  const remove = useDeleteMcpServer();

  const store = (updated: McpServerDetailSchema) => {
    queryClient.setQueryData(getGetMcpServerQueryKey(server.id), updated);
    void queryClient.invalidateQueries({ queryKey: getListMcpServersQueryKey() });
  };

  const testAgain = async () => {
    try {
      const updated = await refresh.mutateAsync({ serverId: server.id });
      store(updated);
      if (updated.last_test_status === "ok") {
        toast.success(
          t("mcp.detail.testOk", { name: updated.display_name, count: formatNumber(updated.tool_count) }),
        );
      } else {
        toast.error(
          t("mcp.detail.testFailed", { reason: t(mcpErrorCopy(updated.last_error_code).title) }),
        );
      }
    } catch (error) {
      toast.error(mcpErrorMessage(error, t));
    }
  };

  const setAsk = async (askBeforeChanges: boolean) => {
    try {
      store(await patch.mutateAsync({ serverId: server.id, data: { ask_before_changes: askBeforeChanges } }));
    } catch (error) {
      toast.error(mcpErrorMessage(error, t));
    }
  };

  const confirmDelete = async () => {
    try {
      await remove.mutateAsync({ serverId: server.id });
      queryClient.removeQueries({ queryKey: getGetMcpServerQueryKey(server.id) });
      await queryClient.invalidateQueries({ queryKey: getListMcpServersQueryKey() });
      toast.success(t("mcp.detail.deleted", { name: server.display_name }));
      navigate("/mcp");
    } catch (error) {
      toast.error(mcpErrorMessage(error, t));
    }
  };

  const health = serverHealth(server);
  const hasKey = server.auth_kind !== "none";

  return (
    <>
      <PageHeader
        eyebrow={t("mcp.page.eyebrow")}
        title={server.display_name}
        description={
          <span className="mcp-summary">
            <HealthPill health={health} errorCode={server.last_error_code} />
            {server.last_tested_at ? (
              <time dateTime={server.last_tested_at} title={formatDateTime(server.last_tested_at)}>
                {t("mcp.row.checked", { time: formatRelative(server.last_tested_at) })}
              </time>
            ) : null}
            <span>
              {t(server.tool_count === 1 ? "mcp.row.toolCountOne" : "mcp.row.toolCountOther", {
                count: formatNumber(server.tool_count),
              })}
            </span>
          </span>
        }
        actions={
          <>
            {back}
            <Button variant="primary" size="sm" disabled={refresh.isPending} onClick={() => void testAgain()}>
              {refresh.isPending ? t("mcp.detail.testing") : t("mcp.detail.testAgain")}
            </Button>
          </>
        }
      />

      <div className="mcp-detail">
        <Panel eyebrow={t("mcp.detail.connection")} className="mcp-panel">
          <dl className="mcp-facts">
            <div>
              <dt>{t("mcp.detail.url")}</dt>
              <dd className="mcp-facts__mono">{server.url}</dd>
            </div>
            <div>
              <dt>{t("mcp.detail.signIn")}</dt>
              <dd>
                {t(`mcp.auth.${server.auth_kind}` as TranslationKey)}
                {server.key_hint ? (
                  <span className="mcp-facts__hint"> · {t("mcp.auth.stored", { hint: server.key_hint })}</span>
                ) : null}
              </dd>
            </div>
            {server.header_names.length > 0 ? (
              <div>
                <dt>{t("mcp.detail.headers")}</dt>
                <dd className="mcp-facts__mono">{server.header_names.join(", ")}</dd>
              </div>
            ) : null}
            <div>
              <dt>{t("mcp.detail.protocol")}</dt>
              <dd className="mcp-facts__mono">{server.protocol_version}</dd>
            </div>
          </dl>
          {health === "error" ? (
            <McpErrorNotice code={server.last_error_code} />
          ) : null}
          <div className="mcp-panel__actions">
            <Button variant="secondary" size="sm" onClick={() => setEditing("edit")}>
              <Icon name="pencil" size={14} />
              {t("mcp.detail.edit")}
            </Button>
            {hasKey ? (
              <Button variant="ghost" size="sm" onClick={() => setEditing("key")}>
                <Icon name="key" size={14} />
                {t("mcp.detail.replaceKey")}
              </Button>
            ) : null}
          </div>
          <SwitchField
            label={t("mcp.detail.enabled")}
            hint={t("mcp.detail.enabledHint")}
            checked={server.enabled}
            disabled={toggling}
            onChange={(enabled) => void toggle(server, enabled)}
          />
        </Panel>

        <ToolsPanel server={server} onAsk={setAsk} askPending={patch.isPending} onStore={store} />

        {server.instructions ? (
          <details className="mcp-disclosure mcp-instructions">
            <summary>{t("mcp.detail.instructions")}</summary>
            <p className="field-help">{t("mcp.detail.instructionsHint")}</p>
            <pre className="mcp-instructions__text">{server.instructions}</pre>
          </details>
        ) : null}

        <div className="mcp-danger">
          <Button variant="danger" size="sm" onClick={() => setDeleting(true)}>
            <Icon name="trash" size={14} />
            {t("mcp.detail.delete")}
          </Button>
        </div>
      </div>

      {editing ? (
        <ServerDialog server={server} focusSecret={editing === "key"} onClose={() => setEditing(null)} />
      ) : null}
      {deleting ? (
        <ConfirmDialog
          eyebrow={t("mcp.detail.deleteEyebrow")}
          title={t("mcp.detail.deleteTitle", { name: server.display_name })}
          description={t("mcp.detail.deleteBody")}
          onClose={() => setDeleting(false)}
          actions={
            <>
              <Button variant="secondary" size="sm" data-autofocus="" onClick={() => setDeleting(false)}>
                {t("mcp.detail.keep")}
              </Button>
              <Button variant="danger" size="sm" disabled={remove.isPending} onClick={() => void confirmDelete()}>
                {t("mcp.detail.deleteConfirm")}
              </Button>
            </>
          }
        >
          {null}
        </ConfirmDialog>
      ) : null}
    </>
  );
}

function ToolsPanel({
  server,
  onAsk,
  askPending,
  onStore,
}: {
  readonly server: McpServerDetailSchema;
  readonly onAsk: (value: boolean) => Promise<void>;
  readonly askPending: boolean;
  readonly onStore: (server: McpServerDetailSchema) => void;
}) {
  const { t, formatNumber } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState("");
  const permission = useSetMcpToolPermission();
  const approve = useApproveMcpTools();
  const pending = server.tools.filter((tool) => tool.state === "pending");
  const active = server.tools.filter((tool) => tool.state !== "pending");
  const visible = filterTools(active, filter);

  const change = async (tool: McpToolSchema, value: Permission) => {
    try {
      onStore(
        await permission.mutateAsync({
          serverId: server.id,
          toolName: tool.name,
          data: { permission: value },
        }),
      );
    } catch (error) {
      toast.error(mcpErrorMessage(error, t));
    }
  };

  const approveAll = async () => {
    try {
      // Approve exactly the definitions on screen; a tool that changed since
      // is refused (mcp_tool_changed) and the page reloads the current list.
      const tools = pending.map((tool) => ({ name: tool.name, definition_hash: tool.definition_hash }));
      onStore(await approve.mutateAsync({ serverId: server.id, data: { tools } }));
      toast.success(t("mcp.detail.approved"));
    } catch (error) {
      toast.error(mcpErrorMessage(error, t));
      void queryClient.invalidateQueries({ queryKey: getGetMcpServerQueryKey(server.id) });
    }
  };

  return (
    <Panel
      eyebrow={t("mcp.detail.tools")}
      className="mcp-panel"
      action={<span className="mcp-muted">{formatNumber(server.tools.length)}</span>}
    >
      <SwitchField
        label={t("mcp.detail.askBeforeChanges")}
        hint={t("mcp.detail.askBeforeChangesHint")}
        checked={server.ask_before_changes}
        disabled={askPending}
        onChange={(value) => void onAsk(value)}
      />
      {pending.length > 0 ? (
        <section className="mcp-pending" aria-labelledby={`mcp-pending-${server.id}`}>
          <h3 id={`mcp-pending-${server.id}`} className="mcp-pending__title">
            <Icon name="info" size={14} />
            {t("mcp.detail.pendingTitle")}
          </h3>
          <p className="field-help">{t("mcp.detail.pendingBody")}</p>
          <ul className="mcp-tools">
            {pending.map((tool) => (
              <ToolRow key={tool.name} tool={tool} pending />
            ))}
          </ul>
          <Button variant="primary" size="sm" disabled={approve.isPending} onClick={() => void approveAll()}>
            {t("mcp.detail.approveAll")}
          </Button>
        </section>
      ) : null}
      {active.length > TOOL_FILTER_THRESHOLD ? (
        <label className="mcp-filter">
          <Icon name="filter" size={14} />
          <input
            className="input"
            type="search"
            value={filter}
            placeholder={t("mcp.detail.filter")}
            aria-label={t("mcp.detail.filter")}
            onChange={(event) => setFilter(event.currentTarget.value)}
          />
        </label>
      ) : null}
      {server.tools.length === 0 ? <p className="mcp-muted">{t("mcp.detail.toolsEmpty")}</p> : null}
      {active.length > 0 && visible.length === 0 ? (
        <p className="mcp-muted">{t("mcp.detail.filterEmpty")}</p>
      ) : null}
      <ul className="mcp-tools">
        {visible.map((tool) => (
          <ToolRow
            key={tool.name}
            tool={tool}
            disabled={permission.isPending}
            onChange={(value) => void change(tool, value)}
          />
        ))}
      </ul>
    </Panel>
  );
}

function ToolRow({
  tool,
  pending = false,
  disabled = false,
  onChange,
}: {
  readonly tool: McpToolSchema;
  readonly pending?: boolean;
  readonly disabled?: boolean;
  readonly onChange?: (value: Permission) => void;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const long = tool.description.length > 140;
  return (
    <li className={`mcp-tool${tool.effective_permission === "off" && !pending ? " is-off" : ""}`}>
      <div className="mcp-tool__head">
        <code className="mcp-tool__name">{tool.name}</code>
        <ToolBadges readOnly={tool.read_only} destructive={tool.destructive} />
        {pending ? <Badge tone="ochre">{t("mcp.detail.needsReview")}</Badge> : null}
      </div>
      {tool.title ? <p className="mcp-tool__title">{tool.title}</p> : null}
      {tool.description ? (
        <p className={`mcp-tool__description${open ? " is-open" : ""}`}>
          {tool.description}
          {long ? (
            <button type="button" className="mcp-link" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
              {open ? t("mcp.detail.less") : t("mcp.detail.more")}
            </button>
          ) : null}
        </p>
      ) : null}
      {!pending && onChange ? (
        <PermissionControl
          tool={tool.name}
          value={tool.effective_permission}
          allowAvailable={tool.allow_available}
          disabled={disabled}
          onChange={onChange}
        />
      ) : null}
    </li>
  );
}
