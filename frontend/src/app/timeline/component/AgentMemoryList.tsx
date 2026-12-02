import { useState } from "react";
import { useQueries } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import type { MemorySchema } from "../../generated-apis-types/schemas";

import { truncate } from "../../../lib/format";
import { memoryReaderUrl } from "../../../lib/library-url";
import { Button } from "../../component/Button";
import { EmptyState } from "../../component/EmptyState";
import { Icon } from "../../component/Icon";
import { QueryState } from "../../component/QueryState";
import {
  MemoryDeprecateDialog,
  MemoryEditDialog,
} from "../../component/memory/MemoryActionDialogs";
import { MemoryReferenceCopy } from "../../component/memory/MemoryReferenceCopy";
import { MemoryStatus } from "../../component/memory/MemoryStatus";
import {
  MemorySubjectBadge,
  isMemoryEditable,
  memoryOrigin,
} from "../../component/memory/MemorySubjectBadge";
import { getListMemoriesQueryOptions } from "../../generated-apis-types/memories/memories";
import { useI18n } from "../../i18n";
import { MemorySubjectSwitch } from "./MemorySubjectSwitch";

const PAGE_SIZE = 30;

function AgentMemoryRow({
  memory,
  onEdit,
  onRetire,
}: {
  readonly memory: MemorySchema;
  readonly onEdit: (memory: MemorySchema) => void;
  readonly onRetire: (memory: MemorySchema) => void;
}) {
  const { t, formatDateTime } = useI18n();
  const origin = memoryOrigin(memory);
  const editable = isMemoryEditable(memory);
  return (
    <li
      className={[
        "agent-memory",
        `agent-memory--${origin}`,
        memory.status === "active" ? "is-active" : "is-deprecated",
      ].join(" ")}
    >
      <header className="agent-memory__head">
        <span className="memory-ref-inline">
          <span className="agent-memory__id">
            {t("memory.common.crystal", { id: memory.memory_id })}
          </span>
          <MemoryReferenceCopy memoryId={memory.memory_id} />
        </span>
        <MemorySubjectBadge origin={origin} />
        <MemoryStatus status={memory.status} small />
        <time className="agent-memory__time" dateTime={memory.update_time}>
          {formatDateTime(memory.update_time)}
        </time>
      </header>
      <Link
        className="agent-memory__title"
        to={memoryReaderUrl(memory.memory_id, "agent")}
        aria-label={t("memory.agentList.open", { id: memory.memory_id })}
      >
        {memory.title || t("memory.common.untitledMemory")}
      </Link>
      <p className="agent-memory__content">{truncate(memory.content, 360)}</p>
      {editable ? (
        <div className="agent-memory__actions">
          <Button variant="secondary" size="sm" onClick={() => onEdit(memory)}>
            <Icon name="pencil" size={14} />
            {t("memory.reader.editText")}
          </Button>
          {memory.status === "active" ? (
            <Button variant="secondary" size="sm" onClick={() => onRetire(memory)}>
              <Icon name="history" size={14} />
              {t("memory.reader.deprecate")}
            </Button>
          ) : null}
        </div>
      ) : (
        <p className="agent-memory__note">{t("memory.subject.storyNote")}</p>
      )}
    </li>
  );
}

/**
 * The agent's memories on the Timeline's Agent tab: its own notes (editable
 * and retirable like the person's memories) and the story memories of the
 * account's story language, which are read-only for everyone but root.
 */
export function AgentMemoryList() {
  const { t, formatNumber } = useI18n();
  const [pages, setPages] = useState(1);
  const [editTarget, setEditTarget] = useState<MemorySchema | null>(null);
  const [retireTarget, setRetireTarget] = useState<MemorySchema | null>(null);
  const queries = useQueries({
    queries: Array.from({ length: pages }, (_, index) =>
      getListMemoriesQueryOptions({
        limit: PAGE_SIZE,
        offset: index * PAGE_SIZE,
        subject: "agent",
      }),
    ),
  });
  const first = queries[0];
  const memories = queries.flatMap((query) => query.data?.resources ?? []);
  const total = first?.data?.total_results ?? 0;
  const loadingMore = queries.slice(1).some((query) => query.isPending);
  const canLoadMore = memories.length < total && !loadingMore;

  return (
    <div className="content-container timeline-page timeline-page--agent">
      <MemorySubjectSwitch active="agent" />
      <header className="timeline-header">
        <div className="timeline-header__copy">
          <div className="timeline-header__kicker">
            <span className="shell-tag">{t("memory.agentList.kicker")}</span>
            <span className="timeline-header__mono">
              {t("memory.agentList.kickerMeta")}
            </span>
          </div>
          <h1 className="page-title">{t("memory.agentList.title")}</h1>
          <p className="page-desc timeline-header__subtitle">
            {t("memory.agentList.description")}
          </p>
        </div>
        {first?.data ? (
          <div className="timeline-header__actions">
            <div className="timeline-range-badge">
              <strong>
                {t("memory.agentList.count", { count: formatNumber(total) })}
              </strong>
            </div>
          </div>
        ) : null}
      </header>

      <div className="timeline-body">
        <QueryState
          loading={first?.isPending ?? true}
          error={first?.error ?? null}
          loadingLabel={t("memory.agentList.loading")}
          empty={memories.length === 0}
          emptyState={
            <EmptyState
              icon="memory"
              title={t("memory.agentList.emptyTitle")}
              description={t("memory.agentList.emptyDescription")}
            />
          }
        >
          <ul className="agent-memory-list">
            {memories.map((memory) => (
              <AgentMemoryRow
                key={memory.memory_id}
                memory={memory}
                onEdit={setEditTarget}
                onRetire={setRetireTarget}
              />
            ))}
          </ul>
          {canLoadMore || loadingMore ? (
            <div className="agent-memory-list__more">
              <Button
                variant="secondary"
                size="sm"
                disabled={loadingMore}
                onClick={() => setPages((count) => count + 1)}
              >
                {t("memory.agentList.loadMore")}
              </Button>
            </div>
          ) : null}
        </QueryState>
      </div>

      {editTarget ? (
        <MemoryEditDialog
          memory={editTarget}
          subject="agent"
          onClose={() => setEditTarget(null)}
        />
      ) : null}
      {retireTarget ? (
        <MemoryDeprecateDialog
          memory={retireTarget}
          subject="agent"
          onClose={() => setRetireTarget(null)}
        />
      ) : null}
    </div>
  );
}
