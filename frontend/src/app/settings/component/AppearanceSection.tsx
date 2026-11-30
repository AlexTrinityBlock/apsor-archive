import { WorkModePanel } from "./WorkModePanel";

/**
 * The Appearance tab (`#settings-appearance`): browser-local preferences for
 * how the interface looks. Work mode is the first; each item applies
 * immediately with no Save and never changes account data.
 */
export function AppearanceSection() {
  return (
    <div className="settings-stack">
      <WorkModePanel />
    </div>
  );
}
