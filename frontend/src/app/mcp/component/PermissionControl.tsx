import { useId } from "react";

import { useI18n } from "../../i18n";
import type { Permission } from "../mcp-rules";

const CHOICES: readonly Permission[] = ["allow", "ask", "off"];

/**
 * Allow / Ask / Off for one tool, as a radio group drawn as a segmented
 * control. Allow is disabled when the server's switch forces Ask.
 */
export function PermissionControl({
  tool,
  value,
  allowAvailable,
  disabled,
  onChange,
}: {
  readonly tool: string;
  readonly value: Permission;
  readonly allowAvailable: boolean;
  readonly disabled: boolean;
  readonly onChange: (value: Permission) => void;
}) {
  const { t } = useI18n();
  const name = useId();
  return (
    <fieldset className="mcp-perm" disabled={disabled}>
      <legend className="visually-hidden">{t("mcp.detail.permissionLegend", { tool })}</legend>
      {CHOICES.map((choice) => {
        const locked = choice === "allow" && !allowAvailable;
        return (
          <label
            key={choice}
            className={`mcp-perm__option${value === choice ? " is-selected" : ""}${locked ? " is-locked" : ""}`}
            title={locked ? t("mcp.detail.allowLocked") : t(`mcp.permission.${choice}Hint`)}
          >
            <input
              className="visually-hidden"
              type="radio"
              name={name}
              value={choice}
              checked={value === choice}
              disabled={locked}
              onChange={() => onChange(choice)}
            />
            {t(`mcp.permission.${choice}`)}
          </label>
        );
      })}
    </fieldset>
  );
}
