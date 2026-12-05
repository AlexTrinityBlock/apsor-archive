import { useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";

import { ApiError } from "../../../apis/fetch-client";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { Panel } from "../../component/Panel";
import { QueryState } from "../../component/QueryState";
import { useToast } from "../../component/Toast";
import {
  getListMcpLanHostsQueryKey,
  useCreateMcpLanHost,
  useDeleteMcpLanHost,
  useListMcpLanHosts,
} from "../../generated-apis-types/mcp/mcp";
import { useI18n, type TranslationKey } from "../../i18n";
import "./McpLanPanel.css";

const LAN_ERRORS: Readonly<Record<string, TranslationKey>> = {
  mcp_lan_host_invalid: "mcp.errors.mcp_lan_host_invalid.hint",
  mcp_lan_host_exists: "mcp.errors.mcp_lan_host_exists.hint",
};

/**
 * Root-only allowlist of home-network hosts and private networks that MCP
 * servers may use. Empty by default: every server must then be public https.
 * Loopback, link-local, and metadata addresses stay blocked by the backend.
 */
export function McpLanPanel() {
  const { t, formatDateTime } = useI18n();
  const toast = useToast();
  const ids = useId();
  const queryClient = useQueryClient();
  const query = useListMcpLanHosts();
  const create = useCreateMcpLanHost();
  const remove = useDeleteMcpLanHost();
  const [pattern, setPattern] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const hosts = query.data?.resources ?? [];

  const refresh = () => queryClient.invalidateQueries({ queryKey: getListMcpLanHostsQueryKey() });

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    try {
      const added = await create.mutateAsync({ data: { pattern: pattern.trim(), note: note.trim() } });
      await refresh();
      setPattern("");
      setNote("");
      toast.success(t("mcp.lan.added", { pattern: added.pattern }));
    } catch (caught) {
      const key = caught instanceof ApiError ? LAN_ERRORS[caught.code] : undefined;
      setError(key ? t(key) : t("mcp.errors.unknown.hint"));
    }
  };

  const drop = async (id: number, value: string) => {
    try {
      await remove.mutateAsync({ hostId: id });
      await refresh();
      toast.success(t("mcp.lan.removed", { pattern: value }));
    } catch {
      toast.error(t("mcp.errors.unknown.hint"));
    }
  };

  return (
    <Panel eyebrow={t("mcp.lan.eyebrow")} title={t("mcp.lan.title")}>
      <div className="mcp-lan">
        <p className="mcp-lan__intro">{t("mcp.lan.description")}</p>
        <form className="mcp-lan__form" onSubmit={(event) => void submit(event)}>
          <label className="field" htmlFor={`${ids}-pattern`}>
            <span className="field-label">{t("mcp.lan.pattern")}</span>
            <input
              id={`${ids}-pattern`}
              className="input"
              autoComplete="off"
              spellCheck={false}
              value={pattern}
              maxLength={253}
              placeholder={t("mcp.lan.patternPlaceholder")}
              aria-invalid={error !== null}
              aria-describedby={error ? `${ids}-error` : undefined}
              onChange={(event) => setPattern(event.currentTarget.value)}
            />
          </label>
          <label className="field" htmlFor={`${ids}-note`}>
            <span className="field-label">{t("mcp.lan.note")}</span>
            <input
              id={`${ids}-note`}
              className="input"
              value={note}
              maxLength={200}
              placeholder={t("mcp.lan.notePlaceholder")}
              onChange={(event) => setNote(event.currentTarget.value)}
            />
          </label>
          <Button
            type="submit"
            variant="primary"
            size="sm"
            disabled={pattern.trim() === "" || create.isPending}
          >
            <Icon name="plus" size={14} />
            {t("mcp.lan.add")}
          </Button>
        </form>
        {error ? (
          <p className="field-error" id={`${ids}-error`} role="alert">
            {error}
          </p>
        ) : null}
        <QueryState
          loading={query.isPending}
          error={query.error}
          loadingLabel={t("mcp.lan.loading")}
          empty={hosts.length === 0}
          emptyState={<p className="mcp-lan__empty">{t("mcp.lan.empty")}</p>}
        >
          <ul className="mcp-lan__list">
            {hosts.map((host) => (
              <li key={host.id} className="mcp-lan__item">
                <div className="mcp-lan__copy">
                  <code>{host.pattern}</code>
                  {host.note ? <span className="mcp-lan__note">{host.note}</span> : null}
                  <time dateTime={host.created_at}>{formatDateTime(host.created_at)}</time>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  iconOnly
                  disabled={remove.isPending}
                  aria-label={t("mcp.lan.remove", { pattern: host.pattern })}
                  onClick={() => void drop(host.id, host.pattern)}
                >
                  <Icon name="trash" size={14} />
                </Button>
              </li>
            ))}
          </ul>
        </QueryState>
      </div>
    </Panel>
  );
}
