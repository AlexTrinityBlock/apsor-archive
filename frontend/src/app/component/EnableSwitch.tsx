import "./shared.css";

/**
 * A compact switch for a list row (MCP servers, schedules); the visible label
 * lives elsewhere. A 44 px hit area around the shared switch track.
 */
export function EnableSwitch({
  checked,
  disabled = false,
  label,
  onChange,
}: {
  readonly checked: boolean;
  readonly disabled?: boolean;
  readonly label: string;
  readonly onChange: (checked: boolean) => void;
}) {
  return (
    <label className="enable-switch">
      <input
        className="switch-field__input"
        type="checkbox"
        role="switch"
        checked={checked}
        disabled={disabled}
        aria-label={label}
        onChange={(event) => onChange(event.currentTarget.checked)}
      />
      <span className="switch-field__track" aria-hidden="true">
        <span className="switch-field__thumb" />
      </span>
    </label>
  );
}
