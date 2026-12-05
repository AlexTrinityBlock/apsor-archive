import { Badge } from "../../component/Badge";
import { useI18n } from "../../i18n";

/**
 * What the server says a tool does. These hints are claims, not guarantees,
 * so every badge carries "As described by the server" as its tooltip.
 */
export function ToolBadges({
  readOnly,
  destructive,
}: {
  readonly readOnly: boolean;
  readonly destructive: boolean;
}) {
  const { t } = useI18n();
  const described = t("mcp.detail.asDescribed");
  return (
    <span className="mcp-badges">
      {readOnly ? (
        <Badge tone="moss" title={described}>
          {t("mcp.badge.readOnly")}
        </Badge>
      ) : (
        <Badge tone="ochre" title={described}>
          {t("mcp.badge.changes")}
        </Badge>
      )}
      {destructive && !readOnly ? (
        <Badge tone="vermilion" title={described}>
          {t("mcp.badge.destructive")}
        </Badge>
      ) : null}
    </span>
  );
}
