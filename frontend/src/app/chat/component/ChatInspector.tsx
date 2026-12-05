import { memo, type RefObject } from "react";
import { Link } from "react-router-dom";

import { Icon } from "../../component/Icon";
import { AgentInspector } from "../../agent/component/AgentInspector";
import {
  InspectorFileStage,
  InspectorMemoryStage,
  useTargetHref,
} from "../../agent/component/inspector/common";
import { useGetFile } from "../../generated-apis-types/files/files";
import { useI18n } from "../../i18n";
import { handleTabListKeyDown } from "../tab-keys";
import type { ResourceTarget, WorkTraceModel } from "../../agent/trace";

export type InspectorTab = "telemetry" | "preview";

const INSPECTOR_TABS: readonly InspectorTab[] = ["telemetry", "preview"];
const inspectorTabId = (tab: InspectorTab) => `chat-inspector-tab-${tab}`;
const INSPECTOR_PANEL_ID = "chat-inspector-panel";

interface ChatInspectorProps {
  readonly inspectorRef: RefObject<HTMLElement | null>;
  readonly tab: InspectorTab;
  readonly onTab: (tab: InspectorTab) => void;
  readonly trace: WorkTraceModel;
  readonly pinnedId: string | null;
  readonly onFollow: () => void;
  readonly previewTarget: ResourceTarget | null;
  readonly onCollapse: () => void;
  readonly narrow: boolean;
}

function PreviewEmpty() {
  const { t } = useI18n();
  return (
    <div className="empty-state chat-preview__empty">
      <span className="empty-state__icon" aria-hidden="true">
        <Icon name="file" size={20} />
      </span>
      <h2 className="empty-state__title">{t("chat.inspector.previewTitle")}</h2>
      <p className="empty-state__description">
        {t("chat.inspector.previewDetail")}
      </p>
    </div>
  );
}

/** Show the file's real name when the citation carried no title. */
function FilePreviewTitle({ fileId, title }: { readonly fileId: number; readonly title: string | null }) {
  const { t } = useI18n();
  const query = useGetFile(fileId, { query: { enabled: title === null, retry: false } });
  return <>{title ?? query.data?.file_name ?? t("chat.inspector.fileFallback", { id: fileId })}</>;
}

function ChatPreview({ target }: { readonly target: ResourceTarget | null }) {
  const { t } = useI18n();
  const href = useTargetHref(target);
  if (!target || href === null) {
    return <PreviewEmpty />;
  }

  const isMemory = target.type === "memory";
  const openLabel = isMemory
    ? t("chat.inspector.openMemory")
    : t("chat.inspector.openInLibrary");
  let code = `memory:${target.id}`;
  if (!isMemory) {
    code = `file:${target.id}`;
    if (target.chunk !== null) {
      code += ` · ${t("chat.common.chunk", { chunk: target.chunk })}`;
    }
  }

  return (
    <div className="chat-preview">
      <header className="chat-preview__head">
        <div>
          <p className="mono-label">
            {isMemory
              ? t("chat.inspector.memoryPreview")
              : t("chat.inspector.documentPreview")}
          </p>
          <strong>
            {isMemory ? (
              target.title ?? t("chat.inspector.memoryFallback", { id: target.id })
            ) : (
              <FilePreviewTitle fileId={target.id} title={target.title ?? null} />
            )}
          </strong>
          <code>{code}</code>
        </div>
        <Link className="text-link" to={href}>
          {openLabel}
          <Icon name="arrow-up-right" size={12} />
        </Link>
      </header>
      <div className="chat-preview__scroll">
        {isMemory ? (
          <InspectorMemoryStage memoryId={target.id} subject={target.subject} />
        ) : (
          <InspectorFileStage fileId={target.id} chunk={target.chunk} />
        )}
      </div>
    </div>
  );
}

/**
 * The inspector column: tool telemetry and in-situ document preview. Memoized
 * so assistant prose tokens re-render it only when its own inputs change.
 */
export const ChatInspector = memo(function ChatInspector({
  inspectorRef,
  tab,
  onTab,
  trace,
  pinnedId,
  onFollow,
  previewTarget,
  onCollapse,
  narrow,
}: ChatInspectorProps) {
  const { t } = useI18n();
  return (
    <aside
      ref={inspectorRef}
      className="panel chat-inspector"
      aria-label={t("chat.inspector.aria")}
      tabIndex={-1}
    >
      <div className="chat-inspector__bar">
        <div
          className="tabs tabs--light chat-inspector__tabs"
          role="tablist"
          aria-label={t("chat.inspector.viewsAria")}
          onKeyDown={(event) =>
            handleTabListKeyDown(event, INSPECTOR_TABS, tab, onTab, inspectorTabId)
          }
        >
          <button
            type="button"
            role="tab"
            id={inspectorTabId("telemetry")}
            aria-controls={INSPECTOR_PANEL_ID}
            aria-selected={tab === "telemetry"}
            tabIndex={tab === "telemetry" ? 0 : -1}
            className={tab === "telemetry" ? "tab is-active" : "tab"}
            onClick={() => onTab("telemetry")}
          >
            <Icon name="command" size={12} />
            {t("chat.inspector.telemetryTab")}
          </button>
          <button
            type="button"
            role="tab"
            id={inspectorTabId("preview")}
            aria-controls={INSPECTOR_PANEL_ID}
            aria-selected={tab === "preview"}
            tabIndex={tab === "preview" ? 0 : -1}
            className={tab === "preview" ? "tab is-active" : "tab"}
            onClick={() => onTab("preview")}
          >
            <Icon name="file" size={12} />
            {t("chat.inspector.previewTab")}
          </button>
        </div>
        {/*
          On desktop the header's inspector toggle collapses this column; the
          phone drawer covers the header, so it keeps its own close button.
        */}
        {narrow ? (
          <button
            type="button"
            className="chat-icon-btn chat-inspector__collapse"
            onClick={onCollapse}
            aria-label={t("chat.inspector.close")}
            title={t("chat.inspector.close")}
          >
            <Icon name="close" size={14} />
          </button>
        ) : null}
      </div>

      <div
        className="chat-inspector__body"
        id={INSPECTOR_PANEL_ID}
        role="tabpanel"
        aria-labelledby={inspectorTabId(tab)}
      >
        {tab === "telemetry" ? (
          <AgentInspector
            items={trace.items}
            pinnedId={pinnedId}
            onFollow={onFollow}
          />
        ) : (
          <ChatPreview target={previewTarget} />
        )}
      </div>
    </aside>
  );
});
