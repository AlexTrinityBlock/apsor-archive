import { useI18n } from "../i18n";
import { Icon } from "./Icon";
import "./shared.css";

/** A small lock beside a system folder's name; its tooltip says what is locked. */
export function SystemFolderLock({ className }: { readonly className?: string }) {
  const { t } = useI18n();
  const hint = t("library.systemFolder.lockedHint");
  return (
    <span
      className={className ? `system-folder-lock ${className}` : "system-folder-lock"}
      title={hint}
      role="img"
      aria-label={hint}
    >
      <Icon name="lock" size={12} />
    </span>
  );
}
