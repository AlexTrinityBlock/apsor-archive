import { Link } from "react-router-dom";

import { Badge } from "../../../component/Badge";
import { ButtonLink } from "../../../component/Button";
import { Icon } from "../../../component/Icon";
import { PageHeader } from "../../../component/PageHeader";
import { useI18n } from "../../../i18n";

import { MemoryEmptyState } from "./MemoryStates";
import {
  memoriesHomeUrl,
  memoryReaderUrl,
  writeMemoryUrl,
  type MemorySubjectView,
} from "../../../../lib/library-url";

interface MemoryMissingProps {
  readonly memoryId?: string;
  readonly invalid?: boolean;
  /** The pool that was searched; the person's own memories by default. */
  readonly subject?: MemorySubjectView;
}

/**
 * Calm 404 and malformed-id state for the memory routes. A `[memory:id]`
 * reference does not say whose memory it is, so a miss in the person's
 * memories offers the same id among the agent's memories.
 */
export function MemoryMissing({
  memoryId,
  invalid = false,
  subject = "user",
}: MemoryMissingProps) {
  const { t } = useI18n();
  const homeUrl = memoriesHomeUrl(subject);
  const homeLabel =
    subject === "agent" ? t("memory.subject.agent") : t("core.nav.timeline");
  let description = t("memory.missing.missingDescriptionFallback");
  if (invalid) {
    description = t("memory.missing.invalidDescription");
  } else if (memoryId) {
    description = t("memory.missing.missingDescription", { id: memoryId });
  }

  return (
    <div className="content-container memory-page memory-missing-page">
      <nav className="memory-breadcrumb" aria-label={t("memory.common.breadcrumbAria")}>
        <Link to={homeUrl}>{homeLabel}</Link>
        <span aria-hidden="true">/</span>
        <span className="memory-breadcrumb__current" aria-current="page">
          {t("memory.missing.breadcrumbCurrent")}
        </span>
      </nav>

      <PageHeader
        headingLevel={2}
        eyebrow={t("memory.missing.eyebrow")}
        title={t("memory.missing.title")}
        description={description}
        meta={<Badge tone="vermilion">404</Badge>}
        actions={
          <ButtonLink to={homeUrl} variant="secondary" size="sm">
            <Icon name="arrow-right" size={15} className="memory-back-icon" />
            {subject === "agent"
              ? t("memory.reader.backToAgentMemories")
              : t("memory.missing.backToTimeline")}
          </ButtonLink>
        }
      />

      <MemoryEmptyState
        icon="memory"
        eyebrow={t("memory.missing.emptyEyebrow")}
        title={t("memory.missing.emptyTitle")}
        description={t("memory.missing.emptyDescription")}
        action={
          <>
            {subject === "user" && memoryId && !invalid ? (
              <ButtonLink
                to={memoryReaderUrl(memoryId, "agent")}
                variant="ink"
                size="sm"
              >
                {t("memory.missing.tryAgent")}
                <Icon name="arrow-right" size={15} />
              </ButtonLink>
            ) : null}
            <ButtonLink
              to={homeUrl}
              variant={subject === "user" && memoryId && !invalid ? "secondary" : "ink"}
              size="sm"
            >
              {subject === "agent"
                ? t("memory.reader.backToAgentMemories")
                : t("memory.missing.browseTimeline")}
              <Icon name="arrow-right" size={15} />
            </ButtonLink>
            <ButtonLink to={writeMemoryUrl()} variant="ghost" size="sm">
              {t("memory.missing.pressNew")}
            </ButtonLink>
          </>
        }
      />
    </div>
  );
}
