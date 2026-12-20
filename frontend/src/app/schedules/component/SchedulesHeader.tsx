import type { ReactNode } from "react";

import { Breadcrumbs, type BreadcrumbItem } from "../../component/Breadcrumbs";
import { WorkspaceBar, WorkspaceBarTools } from "../../component/WorkspaceBar";
import { useI18n } from "../../i18n";
import { scheduleCrumbs, type ScheduleCrumbView } from "../schedule-crumbs";

/**
 * The Schedules header: the Library's workspace bar, with the breadcrumb in
 * the top-left and the page's actions on the right.
 */
export function SchedulesHeader({
  view,
  tools,
}: {
  readonly view: ScheduleCrumbView;
  readonly tools?: ReactNode;
}) {
  const { t } = useI18n();
  const items = scheduleCrumbs(view, {
    root: t("schedules.page.title"),
    pending: "…",
  }).map(
    (crumb, index): BreadcrumbItem => ({
      key: crumb.key,
      label: crumb.label,
      icon: index === 0 ? "clock" : undefined,
      to: crumb.to ?? undefined,
    }),
  );
  return (
    <WorkspaceBar
      className="schedules-bar"
      lead={<Breadcrumbs label={t("schedules.page.breadcrumbs")} items={items} />}
      tools={tools ? <WorkspaceBarTools>{tools}</WorkspaceBarTools> : null}
    />
  );
}
