import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { Icon, type IconName } from "../../../component/Icon";
import { MemoryReferenceCopy } from "../../../component/memory/MemoryReferenceCopy";
import {
  MemorySubjectBadge,
  memoryOrigin,
} from "../../../component/memory/MemorySubjectBadge";
import { useResolvedMemory } from "../../../component/memory/useResolvedMemory";
import { Loader } from "../../../component/Loader";
import { useGetFile } from "../../../generated-apis-types/files/files";
import { useI18n } from "../../../i18n";
import {
  libraryFileUrl,
  memoryReaderUrl,
  type MemorySubjectView,
} from "../../../../lib/library-url";
import { FileRenderer } from "../../../viewer/component/FileViewer";
import { viewerErrorMessage } from "../../../viewer/component/viewer-utils";
import { viewerHref, type ResourceTarget, type TraceItem } from "../../trace";

export interface PanelProps {
  readonly item: TraceItem;
}

/** A quiet loading line that never shifts the inspector's frame. */
export function PanelLoading({ label }: { readonly label: string }) {
  return (
    <div className="pi-panel-state" role="status">
      <Loader size={17} label={label} />
      <span>{label}</span>
    </div>
  );
}

/** An empty or unavailable panel with a stable explanation. */
export function PanelEmpty({
  title,
  detail,
  icon = "info",
}: {
  readonly title: string;
  readonly detail: string;
  readonly icon?: IconName;
}) {
  return (
    <div className="pi-panel-empty">
      <span className="pi-panel-empty__mark" aria-hidden="true">
        <Icon name={icon} size={18} />
      </span>
      <div>
        <strong>{title}</strong>
        <p>{detail}</p>
      </div>
    </div>
  );
}

/** A live tool call has no settled data yet; show the honest state instead. */
export function LivePanel({
  item,
  detail,
}: {
  readonly item: TraceItem;
  readonly detail?: string;
}) {
  const { t } = useI18n();
  return (
    <div className="pi-panel-live" aria-live="polite">
      <span className="pi-panel-live__pulse" aria-hidden="true" />
      <div>
        <strong>
          {t("chat.panels.common.liveReading", {
            tool: item.tool ?? t("chat.panels.common.toolFallback"),
          })}
        </strong>
        <p>{detail ?? t("chat.panels.common.liveDetail")}</p>
      </div>
    </div>
  );
}

export function PanelLink({
  to,
  children,
}: {
  readonly to: string;
  readonly children?: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <Link className="pi-panel-link" to={to}>
      <span>{children ?? t("chat.panels.common.openInViewer")}</span>
      <Icon name="arrow-up-right" size={13} />
    </Link>
  );
}

export function PanelMeta({
  label,
  value,
}: {
  readonly label: string;
  readonly value: ReactNode;
}) {
  return (
    <div className="pi-panel-meta__row">
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}

/** The actual file renderer, resolved from metadata, without ViewerShell. */
export function InspectorFileStage({
  fileId,
  chunk,
  page = null,
}: {
  readonly fileId: number;
  readonly chunk?: number | null;
  /** A shown card's explicit page; the viewer opens there. */
  readonly page?: number | null;
}) {
  const { t } = useI18n();
  const query = useGetFile(fileId, { query: { retry: false } });

  if (query.isLoading) {
    return <PanelLoading label={t("chat.panels.common.fileReading")} />;
  }
  if (query.error || !query.data) {
    return (
      <PanelEmpty
        icon="layers"
        title={t("chat.panels.common.fileOpenError")}
        detail={viewerErrorMessage(query.error, t)}
      />
    );
  }

  const viewerPath = libraryFileUrl(fileId, "files", { chunk, page });

  return (
    <div className="pi-file-stage">
      <div className="pi-file-stage__head">
        <div>
          <p className="eyebrow">
            {chunk
              ? t("chat.panels.common.fileEmbeddedChunk")
              : t("chat.panels.common.fileEmbedded")}
          </p>
          <strong>{query.data.file_name}</strong>
          <code>{query.data.raw_file_path}</code>
        </div>
        <PanelLink to={viewerPath}>
          {t("chat.panels.common.openInLibrary")}
        </PanelLink>
      </div>
      <div className="pi-file-stage__body">
        <FileRenderer file={query.data} chunk={chunk ?? null} page={page} />
      </div>
    </div>
  );
}

const STAGE_READ = { memory_range: 1, trace_history: true } as const;

/**
 * Where a preview's Open action goes. A memory whose pool is unknown (a
 * `[memory:id]` citation, an older card) links to the pool that answered the
 * stage's read, which shares this query, so an agent memory opens the agent's
 * reader instead of a miss among the person's memories.
 */
export function useTargetHref(target: ResourceTarget | null): string | null {
  const memory = target?.type === "memory" ? target : null;
  const resolved = useResolvedMemory(memory?.id ?? 0, STAGE_READ, {
    subject: memory?.subject ?? null,
    enabled: memory !== null,
  });
  if (target === null) {
    return null;
  }
  if (memory !== null && resolved.data !== undefined) {
    return memoryReaderUrl(memory.id, resolved.subject);
  }
  return viewerHref(target);
}

/**
 * A compact pressed-leaf stage for memory panels and preserved resources.
 * `subject` is the pool the caller expects; a citation or an older card does
 * not know it, so a miss among the person's memories reads the agent's.
 */
export function InspectorMemoryStage({
  memoryId,
  subject = null,
}: {
  readonly memoryId: number;
  readonly subject?: MemorySubjectView | null;
}) {
  const { t, formatDateTime } = useI18n();
  const query = useResolvedMemory(memoryId, STAGE_READ, { subject });

  if (query.loading) {
    return <PanelLoading label={t("chat.panels.common.memoryReading")} />;
  }
  if (query.error || !query.data) {
    return (
      <PanelEmpty
        icon="leaf"
        title={t("chat.panels.common.memoryOpenError")}
        detail={viewerErrorMessage(query.error, t)}
      />
    );
  }

  const memory = query.data.target;
  const origin = memoryOrigin(memory);
  return (
    <div className="pi-memory-stage">
      <div className="pi-memory-stage__head">
        <span className="memory-ref-inline">
          <span className="pi-memory-stage__id">memory:{memory.memory_id}</span>
          <MemoryReferenceCopy memoryId={memory.memory_id} />
          {origin === "user" ? null : <MemorySubjectBadge origin={origin} />}
        </span>
        <span className="pi-memory-stage__status">{memory.status}</span>
      </div>
      <blockquote>{memory.content}</blockquote>
      <div className="pi-memory-stage__foot">
        <span>
          {t("chat.panels.common.updated", {
            time: formatDateTime(memory.update_time),
          })}
        </span>
        <PanelLink to={memoryReaderUrl(memory.memory_id, query.subject)}>
          {t("chat.panels.common.fullTrace")}
        </PanelLink>
      </div>
    </div>
  );
}
