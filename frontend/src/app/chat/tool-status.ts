import type { AgentToolStatusSchema } from "../generated-apis-types/schemas";

/**
 * One plain-language line of a step's withheld-tool report: a capability
 * group, whether only part of it was off, and the reason codes with the tools
 * each one covers, in the order the backend recorded them.
 */
export interface ToolStatusLine {
  readonly group: string;
  readonly partial: boolean;
  readonly reasons: ReadonlyArray<{
    readonly reason: string;
    readonly tools: readonly string[];
  }>;
}

/** The `state="partial"` groups named in the injected `<tool_status>` text. */
function partialGroups(injected: string): ReadonlySet<string> {
  const partial = new Set<string>();
  for (const match of injected.matchAll(/<([a-z_]+)\s[^>]*state="partial"/g)) {
    const group = match[1];
    if (group) {
      partial.add(group);
    }
  }
  return partial;
}

/**
 * Group the recorded withheld tools for display. Groups keep the backend's
 * sorted order; inside a group each reason lists the tools it applies to, so
 * mixed reasons ("search: no provider, fetch: allowance used up") stay honest.
 */
export function toolStatusLines(status: AgentToolStatusSchema): ToolStatusLine[] {
  const partial =
    status.format === "tool_status" ? partialGroups(status.injected) : new Set();
  const byGroup = new Map<string, Map<string, string[]>>();
  for (const item of status.withheld) {
    const reasons = byGroup.get(item.group) ?? new Map<string, string[]>();
    const tools = reasons.get(item.reason) ?? [];
    tools.push(item.tool);
    reasons.set(item.reason, tools);
    byGroup.set(item.group, reasons);
  }
  return [...byGroup.entries()].map(([group, reasons]) => ({
    group,
    partial: partial.has(group),
    reasons: [...reasons.entries()].map(([reason, tools]) => ({ reason, tools })),
  }));
}
