import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import type { TrashCrumb } from "../trash-rules";

/**
 * A breadcrumb trail for the basket. On a phone the middle segments are
 * hidden behind a tappable "…" that reveals the whole path in place.
 */
export function TrashCrumbTrail({
  root,
  crumbs,
  href,
}: {
  readonly root: ReactNode;
  readonly crumbs: readonly TrashCrumb[];
  readonly href: (path: string) => string;
}) {
  const { t } = useI18n();
  const [expanded, setExpanded] = useState(false);
  const hasMiddle = crumbs.length > 2;
  return (
    <nav
      className={expanded ? "trash-crumbs is-expanded" : "trash-crumbs"}
      aria-label={t("trash.crumb.aria")}
    >
      <ol>
        <li>{root}</li>
        {crumbs.map((crumb, index) => {
          const middle = index > 0 && index < crumbs.length - 1;
          return [
            hasMiddle && index === 1 ? (
              <li key="ellipsis" className="trash-crumbs__ellipsis">
                <Icon name="chevron-right" size={12} aria-hidden="true" />
                <button
                  type="button"
                  aria-label={t("trash.crumb.showAll")}
                  onClick={() => setExpanded(true)}
                >
                  …
                </button>
              </li>
            ) : null,
            <li key={crumb.path} className={middle ? "trash-crumbs__middle" : undefined}>
              <Icon name="chevron-right" size={12} aria-hidden="true" />
              {index === crumbs.length - 1 ? (
                <span aria-current="page">{crumb.name}</span>
              ) : (
                <Link to={href(crumb.path)}>{crumb.name}</Link>
              )}
            </li>,
          ];
        })}
      </ol>
    </nav>
  );
}
