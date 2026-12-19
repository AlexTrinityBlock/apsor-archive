import type { AgentEntrySchema } from "../../generated-apis-types/schemas";
import type { TimelineToolResult } from "../timeline";
import {
  readToolResultCallId,
  readToolResultMeta,
  type ResourceMeta,
} from "../types";
import { ToolStepCard } from "./ToolStepCard";

/** A persisted tool result rendered as the visible tool step of a turn. */
export function ToolResultCard({
  entry,
  step = null,
  nested,
  selectedTraceId = null,
  onSelectTrace,
  onOpenResource,
}: {
  readonly entry: AgentEntrySchema;
  /** The step of the assistant entry this result immediately follows. */
  readonly step?: number | null;
  /** A `run_code` result's program steps, rendered inside its card. */
  readonly nested?: readonly TimelineToolResult[];
  readonly selectedTraceId?: string | null;
  readonly onSelectTrace?: (traceId: string) => void;
  readonly onOpenResource?: (resource: ResourceMeta) => void;
}) {
  const callId = readToolResultCallId(entry);
  const selected = callId !== null && selectedTraceId === callId;
  return (
    <ToolStepCard
      meta={readToolResultMeta(entry)}
      step={step}
      entryId={entry.id}
      callId={callId}
      selected={selected}
      onSelect={onSelectTrace}
      onOpenResource={onOpenResource}
    >
      {nested && nested.length > 0
        ? nested.map((child) => (
            <div id={`entry-${child.entry.id}`} key={child.entry.id}>
              <ToolResultCard
                entry={child.entry}
                selectedTraceId={selectedTraceId}
                onSelectTrace={onSelectTrace}
                onOpenResource={onOpenResource}
              />
            </div>
          ))
        : null}
    </ToolStepCard>
  );
}
