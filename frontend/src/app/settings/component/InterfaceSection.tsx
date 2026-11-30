import { LanguagePanel } from "./LanguagePanel";
import { WorkModePanel } from "./WorkModePanel";

/**
 * The interface tab (`#settings-language`): the language switcher first, then
 * the browser-local work mode switch. Both apply immediately with no Save.
 */
export function InterfaceSection() {
  return (
    <div className="settings-stack">
      <LanguagePanel />
      <WorkModePanel />
    </div>
  );
}
