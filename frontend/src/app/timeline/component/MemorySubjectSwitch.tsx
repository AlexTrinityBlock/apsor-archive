import { Link } from "react-router-dom";

import {
  memoriesHomeUrl,
  type MemorySubjectView,
} from "../../../lib/library-url";
import { useI18n, type TranslationKey } from "../../i18n";

const SUBJECTS: readonly {
  readonly subject: MemorySubjectView;
  readonly labelKey: TranslationKey;
}[] = [
  { subject: "user", labelKey: "memory.subject.user" },
  { subject: "agent", labelKey: "memory.subject.agent" },
];

/**
 * Your memories · Agent memories. The choice lives in the URL
 * (`?subject=agent`), so a reload, a shared link, and the reader's back link
 * all land on the same view.
 */
export function MemorySubjectSwitch({
  active,
}: {
  readonly active: MemorySubjectView;
}) {
  const { t } = useI18n();
  return (
    <nav className="tabs timeline-subject-switch" aria-label={t("memory.subject.switchAria")}>
      {SUBJECTS.map(({ subject, labelKey }) => {
        const selected = subject === active;
        return (
          <Link
            key={subject}
            to={memoriesHomeUrl(subject)}
            className={selected ? "tab is-active" : "tab"}
            aria-current={selected ? "page" : undefined}
          >
            {t(labelKey)}
          </Link>
        );
      })}
    </nav>
  );
}
