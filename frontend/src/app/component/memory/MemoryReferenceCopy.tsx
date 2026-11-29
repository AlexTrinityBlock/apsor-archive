import "./memory-shared.css";

import { memoryReference } from "../../../lib/memory-reference";
import { useI18n } from "../../i18n";
import { CopyButton } from "../CopyButton";

interface MemoryReferenceCopyProps {
  readonly memoryId: number;
  readonly className?: string;
}

/**
 * The one-click copy control placed beside a memory's location on every
 * memory card and row. It copies the `[memory:id]` reference through the
 * shared `CopyButton`, so icon, size, tooltip, and Copied feedback match
 * every other copy action, and the click never opens the card it sits on.
 */
export function MemoryReferenceCopy({ memoryId, className }: MemoryReferenceCopyProps) {
  const { t } = useI18n();
  const reference = memoryReference(memoryId);
  return (
    <CopyButton
      value={reference}
      iconOnly
      label={t("core.copy.memoryReference")}
      title={t("core.copy.memoryReferenceTitle", { reference })}
      className={["memory-ref-copy", className].filter(Boolean).join(" ")}
    />
  );
}
