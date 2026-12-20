import { useRef, type ReactNode } from "react";

import { Badge } from "../../component/Badge";
import { Icon } from "../../component/Icon";
import { MemoryReferenceCopy } from "../../component/memory/MemoryReferenceCopy";
import { useI18n, type Translate, type TranslatePlural } from "../../i18n";
import { memoryReference } from "../../../lib/memory-reference";
import { formatArgumentValue } from "../format";
import { fullValueText } from "../tool-raw";
import type { ResourceMeta, ToolResultMeta } from "../types";
import {
  buildToolPreview,
  type ToolPreview,
  type ToolPreviewCollection,
  type ToolPreviewExcerpt,
  type ToolPreviewField,
  type ToolPreviewHit,
} from "../tool-preview";
import { isDeclined } from "../file-approval";
import { isScheduleAutoApproved } from "../schedule";
import { readToolOutput, type ToolOutput } from "../tool-output";
import { toolStepLabel } from "../tool-label";
import { McpCallPreviewBody, McpListPreviewBody } from "./McpToolPreview";
import { MemoryStepCard } from "./MemoryStepCard";
import { MoveStepCard } from "./MoveStepCard";
import { RunCodeStepCard } from "./RunCodeStepCard";
import { TrashStepCard } from "./TrashStepCard";
import { UrlDownloadCard } from "./UrlDownloadCard";
import { PlotBlock } from "./PlotBlock";
import { PlotSummary } from "./PlotSummary";
import { ResourceCard } from "./ResourceCard";
import {
  ToolArgumentsCopy,
  ToolErrorDetail,
  ToolFullRecord,
} from "./ToolFullRecord";
import { isToolFailure, toolStatusLabel, toolStatusTone } from "./status";
import { CompanionLoreTrace } from "../../companion/component/CompanionLoreTrace";
import { FileThumbnail } from "../../viewer/component/FileThumbnail";

const VISIBLE_TEXT_LIMIT = 320;
const VISIBLE_ITEMS = 2;

interface ToolStepCardProps {
  readonly meta: ToolResultMeta;
  readonly step?: number | null;
  readonly entryId?: number | null;
  readonly callId?: string | null;
  readonly selected?: boolean;
  readonly onSelect?: (callId: string) => void;
  readonly onOpenResource?: (resource: ResourceMeta) => void;
  /**
   * A `run_code` step's recorded program steps, for its summary; the caller
   * renders the real tool calls among them as rows after the card.
   */
  readonly programSteps?: readonly ToolResultMeta[];
}

function clipText(value: string, limit: number): string {
  const trimmed = value.trim();
  return trimmed.length > limit
    ? `${trimmed.slice(0, limit - 1).trimEnd()}…`
    : trimmed;
}

function externalHref(value: string | null): string | null {
  if (!value) {
    return null;
  }
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:" ? value : null;
  } catch {
    return null;
  }
}

function durationLabel(
  value: number | null,
  t: Translate,
  formatNumber: (value: number) => string,
): string | null {
  if (value === null) {
    return null;
  }
  if (value >= 1_000) {
    return t("chat.timeline.durationSeconds", {
      value: (value / 1_000).toFixed(2),
    });
  }
  return t("chat.timeline.durationMilliseconds", {
    value: formatNumber(value),
  });
}

function HitList({ hits }: { readonly hits: readonly ToolPreviewHit[] }) {
  const { t } = useI18n();
  return (
    <ul className="chat-tool-step__hits">
      {hits.map((hit, index) => {
        const href = externalHref(hit.url);
        return (
          <li className="chat-tool-step__hit" key={`${hit.url ?? "hit"}-${index}`}>
            <div className="chat-tool-step__hit-head">
              {href ? (
                <a href={href} target="_blank" rel="noreferrer noopener">
                  {hit.title ?? href}
                  <Icon name="external" size={11} />
                </a>
              ) : (
                <span>{hit.title ?? t("chat.timeline.untitledResult")}</span>
              )}
            </div>
            {hit.url ? (
              <code className="chat-tool-step__url" title={hit.url}>
                {hit.url}
              </code>
            ) : null}
            {hit.excerpt ? (
              <p className="chat-tool-step__excerpt">{hit.excerpt}</p>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

function SearchPreview({
  preview,
}: {
  readonly preview: Extract<ToolPreview, { kind: "search" }>;
}) {
  const { t, formatNumber, tp } = useI18n();
  const visible = preview.hits.slice(0, VISIBLE_ITEMS);
  const rest = preview.hits.slice(VISIBLE_ITEMS);
  return (
    <section className="chat-tool-step__preview">
      <p className="chat-tool-step__preview-label">
        <span>
          {tp("chat.timeline.searchResults", preview.total)}
        </span>
        {preview.truncated ? (
          <span>{t("chat.timeline.truncated")}</span>
        ) : null}
      </p>
      <HitList hits={visible} />
      {rest.length > 0 ? (
        <details className="chat-tool-step__more">
          <summary>
            {t("chat.timeline.moreItems", {
              count: formatNumber(rest.length),
            })}
          </summary>
          <HitList hits={rest} />
        </details>
      ) : null}
    </section>
  );
}

function FetchPreview({
  preview,
}: {
  readonly preview: Extract<ToolPreview, { kind: "fetch" }>;
}) {
  const { t, formatNumber } = useI18n();
  let pageLabel: string | null = null;
  if (preview.page !== null) {
    pageLabel =
      preview.totalPages !== null
        ? t("chat.timeline.page", {
            page: formatNumber(preview.page),
            total: formatNumber(preview.totalPages),
          })
        : t("chat.timeline.pageOnly", {
            page: formatNumber(preview.page),
          });
  }
  const visible = clipText(preview.content, VISIBLE_TEXT_LIMIT);
  return (
    <section className="chat-tool-step__preview">
      <p className="chat-tool-step__preview-label">
        {preview.url ? (
          <code className="chat-tool-step__url" title={preview.url}>
            {preview.url}
          </code>
        ) : null}
        {pageLabel ? <span>{pageLabel}</span> : null}
        {preview.hasMore ? <span>{t("chat.timeline.hasMore")}</span> : null}
        {preview.contentChars !== null ? (
          <span>
            {t("chat.timeline.charCount", {
              count: formatNumber(preview.contentChars),
            })}
          </span>
        ) : null}
        {preview.truncated ? (
          <span>{t("chat.timeline.truncated")}</span>
        ) : null}
      </p>
      <p className="chat-tool-step__text">{visible}</p>
      {preview.content.length > visible.length ? (
        <details className="chat-tool-step__more">
          <summary>{t("chat.timeline.fullPreview")}</summary>
          <p className="chat-tool-step__text">{preview.content}</p>
        </details>
      ) : null}
    </section>
  );
}

function ExcerptList({
  items,
}: {
  readonly items: readonly ToolPreviewExcerpt[];
}) {
  return (
    <ul className="chat-tool-step__hits">
      {items.map((item, index) => (
        <li className="chat-tool-step__hit" key={`${item.label}-${index}`}>
          <div className="chat-tool-step__hit-head">
            <code className="chat-tool-step__hit-label">{item.label}</code>
            {item.title ? <span>{item.title}</span> : null}
            {item.memoryId ? <MemoryReferenceCopy memoryId={item.memoryId} /> : null}
          </div>
          <p className="chat-tool-step__excerpt">{item.excerpt}</p>
        </li>
      ))}
    </ul>
  );
}

function ExcerptsPreview({
  preview,
}: {
  readonly preview: Extract<ToolPreview, { kind: "excerpts" }>;
}) {
  const { t, formatNumber, tp } = useI18n();
  const visible = preview.items.slice(0, VISIBLE_ITEMS);
  const rest = preview.items.slice(VISIBLE_ITEMS);
  return (
    <section className="chat-tool-step__preview">
      <p className="chat-tool-step__preview-label">
        {tp("chat.timeline.match", preview.total)}
      </p>
      <ExcerptList items={visible} />
      {rest.length > 0 ? (
        <details className="chat-tool-step__more">
          <summary>
            {t("chat.timeline.moreItems", {
              count: formatNumber(rest.length),
            })}
          </summary>
          <ExcerptList items={rest} />
        </details>
      ) : null}
    </section>
  );
}

function TextPreview({
  preview,
}: {
  readonly preview: Extract<ToolPreview, { kind: "text" }>;
}) {
  const { t } = useI18n();
  const visible = clipText(preview.text, VISIBLE_TEXT_LIMIT);
  return (
    <section className="chat-tool-step__preview">
      <p className="chat-tool-step__preview-label">
        <span>{preview.title ?? t("chat.timeline.resultPreview")}</span>
        {preview.memoryId ? (
          <span className="memory-ref-inline">
            <code>{memoryReference(preview.memoryId)}</code>
            <MemoryReferenceCopy memoryId={preview.memoryId} />
          </span>
        ) : null}
      </p>
      <p className="chat-tool-step__text">{visible}</p>
      {preview.text.length > visible.length ? (
        <details className="chat-tool-step__more">
          <summary>{t("chat.timeline.fullPreview")}</summary>
          <p className="chat-tool-step__text">{preview.text}</p>
        </details>
      ) : null}
    </section>
  );
}

const IMAGE_STATUS_KEYS = {
  attached: "chat.timeline.imageAttached",
  thumbnail_attached: "chat.timeline.imageThumbnailAttached",
  thumbnail_fallback: "chat.timeline.imageThumbnailFallback",
  no_vision: "chat.timeline.imageNoVision",
  unavailable: "chat.timeline.imageUnavailable",
} as const;

/** `read_file` on an image: a thumbnail chip saying what the model looked at. */
function ImagePreview({
  preview,
}: {
  readonly preview: Extract<ToolPreview, { kind: "image" }>;
}) {
  const { t } = useI18n();
  const visible = clipText(preview.text, VISIBLE_TEXT_LIMIT);
  const shown =
    preview.status === "attached" ||
    preview.status === "thumbnail_attached" ||
    preview.status === "thumbnail_fallback";
  return (
    <section className="chat-tool-step__preview">
      <p
        className={`chat-tool-step__image-chip${shown ? "" : " is-text-only"}`}
      >
        {preview.thumbnail !== null && preview.fileId !== null ? (
          <FileThumbnail
            fileId={preview.fileId}
            thumbnail={preview.thumbnail}
            className="chat-tool-step__image-thumb"
            fit="cover"
            sizing="fill"
          />
        ) : null}
        <span className="chat-tool-step__image-label">
          <span>{t(IMAGE_STATUS_KEYS[preview.status])}</span>
          {preview.title ? <code>{preview.title}</code> : null}
        </span>
      </p>
      {visible ? <p className="chat-tool-step__text">{visible}</p> : null}
      {preview.text.trim().length > visible.length ? (
        <details className="chat-tool-step__more">
          <summary>{t("chat.timeline.fullPreview")}</summary>
          <p className="chat-tool-step__text">{preview.text}</p>
        </details>
      ) : null}
    </section>
  );
}

function CalculationPreview({
  preview,
}: {
  readonly preview: Extract<ToolPreview, { kind: "calculation" }>;
}) {
  const { t } = useI18n();
  return (
    <section className="chat-tool-step__preview">
      <p className="chat-tool-step__calculation">
        <code>{preview.expression}</code>
        <span>
          {t("chat.tool.calculationResult", { result: preview.formatted })}
        </span>
      </p>
    </section>
  );
}

function FieldList({
  fields,
}: {
  readonly fields: readonly ToolPreviewField[];
}) {
  return (
    <dl className="chat-tool-step__fields">
      {fields.map((field) => (
        <div key={field.key}>
          <dt>{field.key}</dt>
          <dd>{field.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function collectionCount(
  collection: ToolPreviewCollection,
  tp: TranslatePlural,
): string {
  return tp(
    collection.unit === "fields" ? "chat.timeline.fieldCount" : "chat.timeline.itemCount",
    collection.count,
  );
}

/** A short, non-interactive hint for the details disclosure. */
function detailsHint(
  preview: ToolPreview,
  t: Translate,
  tp: TranslatePlural,
  formatNumber: (value: number) => string,
): string | null {
  switch (preview.kind) {
    case "search":
      return tp("chat.timeline.searchResults", preview.total);
    case "fetch":
      if (preview.page === null) {
        return null;
      }
      return preview.totalPages !== null
        ? t("chat.timeline.page", {
            page: formatNumber(preview.page),
            total: formatNumber(preview.totalPages),
          })
        : t("chat.timeline.pageOnly", {
            page: formatNumber(preview.page),
          });
    case "excerpts":
      return tp("chat.timeline.match", preview.total);
    case "mcpList": {
      if (preview.pendingCount > 0) {
        return tp("chat.mcp.awaitingApproval", preview.pendingCount);
      }
      return tp("chat.mcp.toolCount", preview.toolCount);
    }
    case "mcpCall":
      return preview.pending
        ? tp("chat.mcp.awaitingApproval", 1)
        : null;
    default:
      return null;
  }
}

function CollectionList({
  collections,
}: {
  readonly collections: readonly ToolPreviewCollection[];
}) {
  const { tp } = useI18n();
  return (
    <p className="chat-tool-step__collections">
      {collections.map((collection) => {
        const count = collectionCount(collection, tp);
        return (
          <span key={collection.key}>
            <code>{collection.key}</code>
            {collection.label ? <span>{collection.label}</span> : null}
            <span>{count}</span>
          </span>
        );
      })}
    </p>
  );
}

function FieldsPreview({
  preview,
}: {
  readonly preview: Extract<ToolPreview, { kind: "fields" }>;
}) {
  return (
    <section className="chat-tool-step__preview">
      {preview.fields.length > 0 ? (
        <FieldList fields={preview.fields} />
      ) : null}
      {preview.collections.length > 0 ? (
        <CollectionList collections={preview.collections} />
      ) : null}
    </section>
  );
}

function ToolPreviewBody({
  preview,
  running,
}: {
  readonly preview: ToolPreview;
  readonly running: boolean;
}) {
  const { t } = useI18n();
  switch (preview.kind) {
    case "search":
      return <SearchPreview preview={preview} />;
    case "fetch":
      return <FetchPreview preview={preview} />;
    case "excerpts":
      return <ExcerptsPreview preview={preview} />;
    case "text":
      return <TextPreview preview={preview} />;
    case "image":
      return <ImagePreview preview={preview} />;
    case "calculation":
      return <CalculationPreview preview={preview} />;
    case "fields":
      return <FieldsPreview preview={preview} />;
    case "mcpList":
      return <McpListPreviewBody preview={preview} />;
    case "mcpCall":
      return <McpCallPreviewBody preview={preview} />;
    default: {
      const note = running
        ? t("chat.tool.awaitingResult")
        : t("chat.tool.resultNote");
      return <p className="chat-result__note">{note}</p>;
    }
  }
}

/** The model's visible output: a chart, a presented resource, or both. */
function ToolOutputBlock({
  output,
  meta,
  onOpenResource,
}: {
  readonly output: ToolOutput;
  readonly meta: ToolResultMeta;
  readonly onOpenResource?: (resource: ResourceMeta) => void;
}) {
  if (!output.presented) {
    return null;
  }
  return (
    <div className="chat-tool-step__output">
      {meta.resource ? (
        <ResourceCard resource={meta.resource} onOpen={onOpenResource} />
      ) : null}
      {output.hasPlot ? <PlotBlock data={meta.data} /> : null}
    </div>
  );
}

/** The status badge; a library change the person declined reads "Declined". */
function StepStatusBadge({
  status,
  declined,
}: {
  readonly status: string | null;
  readonly declined: boolean;
}) {
  const { t } = useI18n();
  if (declined) {
    return <Badge tone="neutral">{t("chat.approval.files.declined")}</Badge>;
  }
  return (
    <Badge tone={toolStatusTone(status)}>
      {toolStatusLabel(status, t, t("chat.common.recorded"))}
    </Badge>
  );
}

/** A Google action a schedule's opt-in ran without an approval card. */
function AutoRanBadge({ data }: { readonly data: unknown }) {
  const { t } = useI18n();
  return isScheduleAutoApproved(data) ? (
    <Badge tone="neutral">{t("chat.approval.autoRan")}</Badge>
  ) : null;
}

function DeclinedNote() {
  const { t } = useI18n();
  return (
    <p className="chat-memory-step__note" role="status">
      <Icon name="info" size={13} />
      {t("chat.approval.files.declinedNote")}
    </p>
  );
}

/** One readable tool step shared by persisted history and the live stream. */
export function ToolStepCard(props: ToolStepCardProps) {
  if (props.meta.tool === "run_code") {
    return (
      <RunCodeStepCard
        meta={props.meta}
        programSteps={props.programSteps}
        step={props.step}
        entryId={props.entryId}
        callId={props.callId}
        selected={props.selected}
        onSelect={props.onSelect}
      />
    );
  }
  // A memory write reads as its own short block: what is remembered and
  // whether it landed, in the same place as every other tool step.
  if (props.meta.tool === "save_memory") {
    return (
      <MemoryStepCard
        meta={props.meta}
        step={props.step}
        entryId={props.entryId}
        callId={props.callId}
        selected={props.selected}
        onSelect={props.onSelect}
      />
    );
  }
  if (props.meta.tool === "trash") {
    return (
      <TrashStepCard
        meta={props.meta}
        step={props.step}
        entryId={props.entryId}
        callId={props.callId}
        selected={props.selected}
        onSelect={props.onSelect}
      />
    );
  }
  if (props.meta.tool === "move_file_directory") {
    return (
      <MoveStepCard
        meta={props.meta}
        step={props.step}
        entryId={props.entryId}
        callId={props.callId}
        selected={props.selected}
        onSelect={props.onSelect}
      />
    );
  }
  if (props.meta.tool === "download_url") {
    return (
      <UrlDownloadCard
        meta={props.meta}
        step={props.step}
        entryId={props.entryId}
        callId={props.callId}
        selected={props.selected}
        onSelect={props.onSelect}
      />
    );
  }
  return <GenericToolStepCard {...props} />;
}

/** `get_tools` passes its tool ids as a list of strings. */
function isStringList(value: unknown): boolean {
  return (
    Array.isArray(value) && value.every((item) => typeof item === "string")
  );
}

function GenericToolStepCard({
  meta,
  step = null,
  entryId = null,
  callId = null,
  selected = false,
  onSelect,
  onOpenResource,
}: ToolStepCardProps) {
  const { t, tp, formatNumber } = useI18n();
  const argumentsRef = useRef<HTMLDivElement>(null);
  const toolName = toolStepLabel(
    meta.tool,
    meta.resource?.resourceType ?? null,
    t,
    meta.arguments,
  );
  // A library change the person declined is not a failure: nothing changed.
  const declined = isDeclined(meta.errorCode);
  const failed = isToolFailure(meta.status) && !declined;
  const running =
    meta.status?.toLowerCase() === "running" ||
    meta.status?.toLowerCase() === "pending";
  const duration = durationLabel(meta.durationMs, t, formatNumber);
  const output = readToolOutput(meta);
  const preview: ToolPreview = output.presented
    ? { kind: "none" }
    : buildToolPreview(meta.tool, meta.data);
  const hint = detailsHint(preview, t, tp, formatNumber);
  const argumentsList = meta.arguments ? Object.entries(meta.arguments) : [];
  const argumentPairs =
    meta.tool === "render_plot"
      ? []
      : argumentsList
          .filter(([, value]) => {
            return (
              (meta.tool === "get_tools" && isStringList(value)) ||
              typeof value === "string" ||
              typeof value === "number" ||
              typeof value === "boolean"
            );
          })
          .slice(0, 3)
          .map(([key, value]) => ({
            key,
            value: formatArgumentValue(value),
          }));

  let argumentsBody: ReactNode = null;
  if (meta.tool === "render_plot") {
    argumentsBody = (
      <PlotSummary arguments={meta.arguments} data={meta.data} />
    );
  } else if (argumentsList.length > 0) {
    argumentsBody = (
      <dl>
        {argumentsList.map(([key, value]) => (
          <div key={key}>
            <dt>{key}</dt>
            <dd>{fullValueText(value)}</dd>
          </div>
        ))}
      </dl>
    );
  }

  const className = [
    "chat-result",
    "chat-tool-step",
    selected ? "is-active" : null,
    failed ? "is-error" : null,
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <article className={className} aria-busy={running || undefined} data-call-id={callId ?? undefined}>
      <header className="chat-result__head chat-tool-step__head">
        <span className="chat-result__mark" aria-hidden="true">
          <Icon name="layers" size={15} />
        </span>
        <div className="chat-result__heading">
          <p className="eyebrow">{t("chat.timeline.toolStep")}</p>
          <h3>
            <code>{toolName}</code>
          </h3>
        </div>
        <span className="chat-tool-step__badges">
          <StepStatusBadge status={meta.status} declined={declined} />
          <AutoRanBadge data={meta.data} />
          {duration ? (
            <span className="chat-tool-step__duration">{duration}</span>
          ) : null}
        </span>
        {callId && onSelect ? (
          <button
            type="button"
            className="chat-tool-step__inspect"
            onClick={() => onSelect(callId)}
            aria-pressed={selected}
            title={t("chat.tool.inspect")}
          >
            <Icon name="command" size={11} />
            {t("chat.timeline.inspect")}
          </button>
        ) : null}
      </header>

      <p className="chat-result__meta chat-tool-step__meta">
        {step !== null ? (
          <span>{t("chat.timeline.step", { step })}</span>
        ) : null}
        {entryId !== null ? (
          <span>{t("chat.tool.entry", { id: entryId })}</span>
        ) : null}
        {callId ? (
          <span className="chat-tool-step__call" title={callId}>
            {t("chat.timeline.callId", { id: callId })}
          </span>
        ) : null}
        {meta.errorCode ? (
          <span className="chat-result__error-code">
            {t("chat.timeline.errorCode", { code: meta.errorCode })}
          </span>
        ) : null}
      </p>

      {declined ? <DeclinedNote /> : null}

      <ToolOutputBlock
        output={output}
        meta={meta}
        onOpenResource={onOpenResource}
      />

      <details className="chat-tool-step__details">
        <summary className="chat-tool-step__details-summary">
          <span className="chat-tool-step__details-label">
            {t("chat.timeline.details")}
          </span>
          {hint ? (
            <span className="chat-tool-step__details-hint">{hint}</span>
          ) : null}
        </summary>
        <div className="chat-tool-step__details-body">
          <CompanionLoreTrace data={meta.data} />
          {argumentPairs.length > 0 ? (
            <p className="chat-tool-step__args-line">
              <span className="chat-tool-step__args-label">
                {t("chat.timeline.arguments")}
              </span>
              {argumentPairs.map((pair) => (
                <span key={pair.key}>
                  <code>{pair.key}</code>
                  {pair.value}
                </span>
              ))}
            </p>
          ) : null}

          {!output.presented ? (
            <ToolPreviewBody preview={preview} running={running} />
          ) : null}

          {argumentsBody ? (
            <details className="chat-result__args">
              <summary>{t("chat.tool.argumentsUsed")}</summary>
              {meta.arguments ? (
                <ToolArgumentsCopy
                  args={meta.arguments}
                  target={argumentsRef}
                />
              ) : null}
              <div ref={argumentsRef}>{argumentsBody}</div>
            </details>
          ) : null}

          {failed && meta.detail ? (
            <ToolErrorDetail detail={meta.detail} />
          ) : null}

          <ToolFullRecord raw={meta.rawResult} data={meta.data} />
        </div>
      </details>
    </article>
  );
}
