import { useI18n } from "../../i18n";
import { mcpErrorCopy, type ServerHealth } from "../mcp-rules";

/** A status dot plus words, never colour alone. */
export function HealthPill({
  health,
  errorCode,
}: {
  readonly health: ServerHealth;
  readonly errorCode?: string | null;
}) {
  const { t } = useI18n();
  const label =
    health === "error" && errorCode ? t(mcpErrorCopy(errorCode).title) : t(`mcp.health.${health}`);
  return (
    <span className={`mcp-health mcp-health--${health}`}>
      <span className={`mcp-dot mcp-dot--${health}`} aria-hidden="true" />
      {label}
    </span>
  );
}
