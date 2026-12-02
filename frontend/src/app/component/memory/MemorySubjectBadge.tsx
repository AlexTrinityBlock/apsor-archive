import type { MemorySchema } from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import { Badge } from "../Badge";

/** Whose memory a row is: the person's, the agent's own, or a story memory. */
export type MemoryOrigin = "user" | "agent" | "story";

/** Read a row's origin; `is_story` wins so a story row is never editable. */
export function memoryOrigin(
  memory: Pick<MemorySchema, "subject" | "is_story">,
): MemoryOrigin {
  if (memory.is_story === true || memory.subject === "story") {
    return "story";
  }
  return memory.subject === "agent" ? "agent" : "user";
}

/** Story memories are immutable for the person and the agent alike. */
export function isMemoryEditable(
  memory: Pick<MemorySchema, "subject" | "is_story">,
): boolean {
  return memoryOrigin(memory) !== "story";
}

interface MemorySubjectBadgeProps {
  readonly origin: MemoryOrigin;
}

/** A small "Story", "Agent memory", or "User memory" label. */
export function MemorySubjectBadge({ origin }: MemorySubjectBadgeProps) {
  const { t } = useI18n();
  if (origin === "story") {
    return (
      <Badge tone="ochre" className="memory-subject-badge">
        {t("memory.subject.storyBadge")}
      </Badge>
    );
  }
  if (origin === "agent") {
    return (
      <Badge tone="ink" className="memory-subject-badge">
        {t("memory.subject.agentBadge")}
      </Badge>
    );
  }
  return (
    <Badge tone="moss" className="memory-subject-badge">
      {t("memory.subject.userBadge")}
    </Badge>
  );
}
