/** The Schedules list route, the root of every Schedules breadcrumb. */
export const SCHEDULES_HOME_URL = "/schedules";

export interface ScheduleCrumb {
  readonly key: string;
  readonly label: string;
  /** A link back up the trail; `null` marks the current page. */
  readonly to: string | null;
}

export type ScheduleCrumbView =
  | { readonly kind: "list" }
  /** One schedule; `name` is `null` while it loads or when it does not exist. */
  | { readonly kind: "detail"; readonly name: string | null };

/**
 * The Schedules breadcrumb: "Schedules" on the list, "Schedules › name" on a
 * schedule. Editing is a dialog over the schedule, so it keeps the detail
 * trail and the list stays one click away.
 */
export function scheduleCrumbs(
  view: ScheduleCrumbView,
  labels: { readonly root: string; readonly pending: string },
): ScheduleCrumb[] {
  if (view.kind === "list") {
    return [{ key: "root", label: labels.root, to: null }];
  }
  return [
    { key: "root", label: labels.root, to: SCHEDULES_HOME_URL },
    { key: "schedule", label: view.name ?? labels.pending, to: null },
  ];
}
