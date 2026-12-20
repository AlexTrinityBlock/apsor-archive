import { Icon, type IconName } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { truncate } from "../../../lib/format";
import { formatArgumentValue } from "../format";
import { readCalculationResult } from "../plot";
import type { ToolCallMeta, ToolResultMeta } from "../types";
import { toolStepLabel } from "../tool-label";
import { toolStatusLabel } from "./status";

interface ToolCallCardProps {
  readonly call: ToolCallMeta;
  readonly result: ToolResultMeta | null;
  readonly index: number;
  readonly selected?: boolean;
  readonly onSelect?: (callId: string) => void;
}

/** Tools with their own mark; every other tool shows the spark. */
const TOOL_ICONS: Readonly<Partial<Record<string, IconName>>> = {
  trash: "paperBasket",
  move_file_directory: "move",
  download_url: "arrow-down",
};

function argumentSummary(call: ToolCallMeta, noArguments: string): string {
  if (call.name === "render_plot") {
    const title = call.arguments?.title;
    const caption = call.arguments?.caption;
    if (typeof title === "string" && title.trim().length > 0) {
      return title.trim();
    }
    if (typeof caption === "string" && caption.trim().length > 0) {
      return caption.trim();
    }
    return noArguments;
  }
  if (call.arguments) {
    const first = Object.entries(call.arguments)[0];
    if (first) {
      return `${first[0]}: ${formatArgumentValue(first[1])}`;
    }
  }
  if (call.rawArguments) {
    return truncate(call.rawArguments, 90);
  }
  return noArguments;
}

function formatDuration(value: number | null | undefined): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (value >= 1_000) {
    return `${(value / 1_000).toFixed(2)} s`;
  }
  return `${value} ms`;
}

/** A compact tool step. Selecting it pins the matching inspector trace item. */
export function ToolCallCard({
  call,
  result,
  index,
  selected = false,
  onSelect,
}: ToolCallCardProps) {
  const { t } = useI18n();
  const resourceType =
    call.arguments?.resource_type === "file" ||
    call.arguments?.resource_type === "memory"
      ? call.arguments.resource_type
      : null;
  const toolName = toolStepLabel(call.name, resourceType, t, call.arguments);
  const status = result?.status ?? null;
  const statusLabel = toolStatusLabel(
    status,
    t,
    result ? t("chat.common.recorded") : t("chat.tool.awaitingResult"),
  );
  const duration = formatDuration(result?.durationMs);
  const isError = status?.toLowerCase() === "error";
  const calculation =
    call.name === "calculate" ? readCalculationResult(result?.data) : null;

  const className = [
    "tool-step-chip",
    selected ? "is-active" : null,
    isError ? "is-error" : null,
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <button
      type="button"
      className={className}
      onClick={onSelect ? () => onSelect(call.id) : undefined}
      aria-pressed={onSelect ? selected : undefined}
      title={onSelect ? t("chat.tool.inspect") : undefined}
    >
      <span className="tool-step-chip__left">
        <span className="tool-step-chip__index" aria-hidden="true">
          {String(index + 1).padStart(2, "0")}
        </span>
        <Icon name={TOOL_ICONS[call.name] ?? "spark"} size={12} />
        <code className="tool-step-chip__name">{toolName}</code>
        <span className="tool-step-chip__args">
          {argumentSummary(call, t("chat.tool.noArguments"))}
        </span>
      </span>
      <span className="tool-step-chip__right">
        {calculation ? (
          <span className="tool-step-chip__calc">
            {t("chat.tool.calculationResult", {
              result: calculation.formatted,
            })}
          </span>
        ) : null}
        {duration ? <span>{duration}</span> : null}
        <span
          className={
            isError
              ? "tool-step-chip__status is-error"
              : "tool-step-chip__status"
          }
        >
          {statusLabel}
        </span>
      </span>
    </button>
  );
}
