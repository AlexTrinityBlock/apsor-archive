import { Panel } from "../../component/Panel";
import { SwitchField } from "../../component/SwitchField";
import { WorkIcon, type WorkIconName } from "../../component/WorkModeIcons";
import { useWorkModeSetting } from "../../hook/useWorkMode";
import { useI18n } from "../../i18n";

const PREVIEW_ICONS: readonly WorkIconName[] = [
  "archive-core",
  "grounded-answer",
  "memory-constellation",
];

/**
 * Work mode, the first Appearance preference: a browser-local switch that
 * hides the chat librarian and swaps her portraits for knowledge-graph icons.
 * It applies immediately, is stored only in this browser, and never changes
 * the account's companion settings.
 */
export function WorkModePanel() {
  const { t } = useI18n();
  const [workMode, setWorkMode] = useWorkModeSetting();
  return (
    <Panel eyebrow={t("core.workModePanel.eyebrow")} title={t("core.workModePanel.title")}>
      <div className="work-mode-panel">
        <SwitchField
          label={t("core.workModePanel.label")}
          hint={t("core.workModePanel.hint")}
          checked={workMode}
          disabled={false}
          onChange={setWorkMode}
        />
        <div className="work-mode-panel__preview" aria-hidden="true">
          {PREVIEW_ICONS.map((name) => (
            <span key={name} className="work-mode-panel__glyph">
              <WorkIcon name={name} size={20} />
            </span>
          ))}
        </div>
        <p className="work-mode-panel__note">{t("core.workModePanel.note")}</p>
      </div>
    </Panel>
  );
}
