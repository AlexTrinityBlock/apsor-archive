import type { HTMLAttributes, ReactNode } from "react";

import "./workspace-bar.css";

interface WorkspaceBarProps extends Omit<HTMLAttributes<HTMLElement>, "children"> {
  /** The top-left slot: a breadcrumb trail. */
  readonly lead: ReactNode;
  /** The top-right slot: the page's actions, wrapped in `WorkspaceBarTools`. */
  readonly tools?: ReactNode;
  /** Replaces the lead and tools row at the same position while present. */
  readonly row?: ReactNode;
  /** Extra classes for the replacement row. */
  readonly rowClassName?: string;
  /** Further header rows below the lead row (the Library's tab strip). */
  readonly children?: ReactNode;
}

/**
 * The workspace header shell shared by the Library and Schedules: a flush,
 * full-width bar whose first row holds the breadcrumb on the left and the
 * page's actions on the right, so every workspace header has the same height
 * and spacing.
 */
export function WorkspaceBar({
  lead,
  tools = null,
  row = null,
  rowClassName,
  children = null,
  className,
  ...rest
}: WorkspaceBarProps) {
  return (
    <header className={className ? `workspace-bar ${className}` : "workspace-bar"} {...rest}>
      {row ? (
        <div className={rowClassName ? `workspace-bar__row ${rowClassName}` : "workspace-bar__row"}>
          {row}
        </div>
      ) : (
        <div className="workspace-bar__row">
          <div className="workspace-bar__lead">{lead}</div>
          {tools}
        </div>
      )}
      {children}
    </header>
  );
}

/** The right-hand action group of a `WorkspaceBar` row. */
export function WorkspaceBarTools({ children }: { readonly children: ReactNode }) {
  return <div className="workspace-bar__tools">{children}</div>;
}
