/**
 * Pure rules for a schedule's model: what Default resolves to (the account's
 * schedule slot, which follows the primary while empty), whether the choice
 * is worth offering, and how the stored choice reads.
 */

import type { MyModelAssignmentSchema } from "../generated-apis-types/schemas";

/** One endpoint the account may choose. */
export interface ScheduleModelOption {
  readonly id: number;
  readonly label: string;
}

/** The account's schedule slot: its endpoint id and label. */
export function scheduleSlot(
  assignment: MyModelAssignmentSchema | null | undefined,
): { readonly id: number | null; readonly label: string | null } {
  if (!assignment) {
    return { id: null, label: null };
  }
  return {
    id: assignment.schedule_provider_config_id ?? assignment.chat_provider_config_id,
    label: assignment.schedule_provider_label ?? assignment.chat_provider_label,
  };
}

/** The selectable endpoints, deduplicated by id. */
export function scheduleModelOptions(
  assignment: MyModelAssignmentSchema | null | undefined,
): ScheduleModelOption[] {
  const seen = new Set<number>();
  const options: ScheduleModelOption[] = [];
  for (const endpoint of assignment?.selectable_endpoints ?? []) {
    if (!seen.has(endpoint.id)) {
      seen.add(endpoint.id);
      options.push({ id: endpoint.id, label: endpoint.label });
    }
  }
  return options;
}

/**
 * Offer the field when there are two distinct choices (Default counts as the
 * option it resolves to), or whenever a choice is stored.
 */
export function modelFieldVisible(
  options: readonly ScheduleModelOption[],
  value: number | null,
  slotId: number | null,
): boolean {
  if (value !== null) {
    return true;
  }
  const ids = new Set(options.map((option) => option.id));
  return ids.size + (slotId !== null && ids.has(slotId) ? 0 : 1) >= 2;
}

/** How a stored choice reads, before translation. */
export type ScheduleModelLabel =
  | { readonly kind: "default"; readonly label: string | null }
  | { readonly kind: "chosen"; readonly label: string }
  | { readonly kind: "unavailable"; readonly label: string };

export function scheduleModelLabel(
  options: readonly ScheduleModelOption[],
  value: number | null,
  slotLabel: string | null,
): ScheduleModelLabel {
  if (value === null) {
    return { kind: "default", label: slotLabel };
  }
  const option = options.find((item) => item.id === value);
  return option
    ? { kind: "chosen", label: option.label }
    : { kind: "unavailable", label: `#${value}` };
}
