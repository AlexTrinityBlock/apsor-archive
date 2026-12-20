import { useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { useI18n } from "../i18n";
import { hasMiddleCrumbs, isMiddleCrumb } from "./breadcrumb-fold";
import { Icon, type IconName } from "./Icon";
import "./workspace-bar.css";

type CrumbButtonProps = Omit<
  ButtonHTMLAttributes<HTMLButtonElement>,
  "type" | "className" | "onClick" | "children"
>;

export interface BreadcrumbItem {
  readonly key: string;
  readonly label: ReactNode;
  /** Shown before the label; the root crumb of a workspace carries its icon. */
  readonly icon?: IconName;
  /** A link crumb. */
  readonly to?: string;
  /** A button crumb, for in-page navigation. Ignored when `to` is set. */
  readonly onSelect?: () => void;
  /** Extra classes, such as a drop-target state. */
  readonly className?: string;
  /** Extra button attributes, such as drag-and-drop handlers. */
  readonly buttonProps?: CrumbButtonProps;
}

/**
 * A workspace breadcrumb trail. The first crumb is the workspace root, set as
 * the header title. A crumb with `to` is a link, one with `onSelect` a button,
 * and one with neither is the current page (`aria-current="page"`). On a phone
 * the crumbs between the root and the last fold behind a "…" button that
 * reveals the whole trail in place.
 */
export function Breadcrumbs({
  label,
  items,
}: {
  /** The accessible name of the trail. */
  readonly label: string;
  readonly items: readonly BreadcrumbItem[];
}) {
  const { t } = useI18n();
  const [expanded, setExpanded] = useState(false);
  const folds = hasMiddleCrumbs(items.length);

  return (
    <nav className={expanded ? "crumbs is-expanded" : "crumbs"} aria-label={label}>
      <ol>
        {items.map((item, index) => {
          const middle = isMiddleCrumb(index, items.length);
          const separator =
            index === 0 ? null : (
              <span className="crumbs__sep" aria-hidden="true">
                <Icon name="chevron-right" size={11} />
              </span>
            );
          return [
            folds && index === 1 ? (
              <li key="crumbs-ellipsis" className="crumbs__ellipsis">
                {separator}
                <button
                  type="button"
                  className="crumb"
                  aria-label={t("core.breadcrumbs.showAll")}
                  onClick={() => setExpanded(true)}
                >
                  …
                </button>
              </li>
            ) : null,
            <li key={item.key} className={middle ? "crumbs__middle" : undefined}>
              {separator}
              <Crumb item={item} root={index === 0} />
            </li>,
          ];
        })}
      </ol>
    </nav>
  );
}

function Crumb({ item, root }: { readonly item: BreadcrumbItem; readonly root: boolean }) {
  const classes = ["crumb"];
  if (root) {
    classes.push("crumb--root");
  }
  if (item.className) {
    classes.push(item.className);
  }
  const content = (
    <>
      {item.icon ? <Icon name={item.icon} size={15} /> : null}
      <span className="crumb__label">{item.label}</span>
    </>
  );

  if (item.to !== undefined) {
    return (
      <Link className={classes.join(" ")} to={item.to}>
        {content}
      </Link>
    );
  }
  if (item.onSelect) {
    return (
      <button
        type="button"
        className={classes.join(" ")}
        onClick={item.onSelect}
        {...item.buttonProps}
      >
        {content}
      </button>
    );
  }
  classes.push("is-current");
  return (
    <span className={classes.join(" ")} aria-current="page">
      {content}
    </span>
  );
}
