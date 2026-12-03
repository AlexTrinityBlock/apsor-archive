import { useI18n } from "../../i18n";
import {
  ExcerptContinues,
  LightMarkdown,
  PlainTextLines,
} from "../../component/LightMarkdown";
import {
  isNumericCell,
  type LivePreview,
  type PreviewTable,
} from "../card-preview";

/*
 * Live previews inside a chat file card. The card itself is a button, so
 * every element here is phrasing content (spans styled as blocks). Archive
 * text only ever becomes React text children: nothing is parsed as HTML.
 */

function LiveTextPage({
  preview,
  title,
}: {
  readonly preview: Extract<LivePreview, { type: "markdown" | "text" }>;
  readonly title: string;
}) {
  const { t } = useI18n();
  return (
    <span
      className="chat-resource__thumb chat-live-page"
      aria-label={t("chat.resource.textPreviewAria")}
      title={title}
      role="group"
    >
      {preview.type === "markdown" ? (
        <LightMarkdown text={preview.text} />
      ) : (
        <PlainTextLines text={preview.text} />
      )}
      {preview.truncated ? <ExcerptContinues /> : null}
    </span>
  );
}

function LiveTable({
  table,
  title,
}: {
  readonly table: PreviewTable;
  readonly title: string;
}) {
  const { t } = useI18n();
  const [header, ...body] = table.rows;
  const more = [
    table.truncatedRows ? t("chat.resource.tableMoreRows") : null,
    table.truncatedCols ? t("chat.resource.tableMoreColumns") : null,
  ].filter((item): item is string => item !== null);
  const columns = header.length;
  return (
    <span
      className="chat-resource__thumb chat-live-table"
      aria-label={t("chat.resource.tablePreviewAria")}
      title={title}
      role="group"
    >
      {table.sheet === null ? null : (
        <span className="chat-live-table__sheet">
          {t("chat.resource.tableSheet", { sheet: table.sheet })}
        </span>
      )}
      <span
        className="chat-live-table__grid"
        style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
      >
        {header.map((cell, column) => (
          <span
            key={`h-${column}`}
            className={`chat-live-table__cell chat-live-table__cell--head${
              isNumericCell(cell) ? " is-numeric" : ""
            }`}
          >
            {cell}
          </span>
        ))}
        {body.map((row, rowIndex) =>
          row.map((cell, column) => (
            <span
              key={`${rowIndex}-${column}`}
              className={`chat-live-table__cell${isNumericCell(cell) ? " is-numeric" : ""}`}
            >
              {cell}
            </span>
          )),
        )}
      </span>
      {more.length > 0 ? (
        <span className="chat-live-table__more">{more.join(" · ")}</span>
      ) : null}
    </span>
  );
}

/** The live text page or mini table a text or tabular file card paints. */
export function CardLivePreview({
  preview,
  title,
}: {
  readonly preview: Exclude<LivePreview, { type: "tile" }>;
  readonly title: string;
}) {
  if (preview.type === "table") {
    return <LiveTable table={preview.table} title={title} />;
  }
  return <LiveTextPage preview={preview} title={title} />;
}
