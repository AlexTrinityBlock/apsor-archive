// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { SCHEDULES_HOME_URL, scheduleCrumbs } from "./schedule-crumbs";

const labels = { root: "Schedules", pending: "…" };

describe("schedule breadcrumbs", () => {
  test("the list is the current root", () => {
    expect(scheduleCrumbs({ kind: "list" }, labels)).toEqual([
      { key: "root", label: "Schedules", to: null },
    ]);
  });

  test("a schedule links back to the list and names itself", () => {
    expect(scheduleCrumbs({ kind: "detail", name: "Morning mail" }, labels)).toEqual([
      { key: "root", label: "Schedules", to: SCHEDULES_HOME_URL },
      { key: "schedule", label: "Morning mail", to: null },
    ]);
  });

  test("a loading or missing schedule still offers the way back", () => {
    const crumbs = scheduleCrumbs({ kind: "detail", name: null }, labels);
    expect(crumbs[0].to).toBe("/schedules");
    expect(crumbs[1]).toEqual({ key: "schedule", label: "…", to: null });
  });
});
