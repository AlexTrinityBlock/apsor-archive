/**
 * Pure rules behind the composer's model picker: what Default resolves to,
 * when the picker is worth showing, what its button says, and which items its
 * menu lists. React-free so they are unit-tested without a DOM.
 */

import type { MyModelAssignmentSchema } from "../generated-apis-types/schemas";

/** One endpoint the account may choose (the me-assignment's `selectable_endpoints`). */
export interface ModelChoiceOption {
  readonly id: number;
  readonly label: string;
  readonly model: string | null;
}

/** The endpoint Default resolves to in this conversation. */
export interface ModelDefault {
  readonly id: number | null;
  readonly label: string | null;
  readonly model: string | null;
}

export const NO_DEFAULT: ModelDefault = { id: null, label: null, model: null };

/**
 * Default for a conversation: the schedule slot for a schedule's
 * conversation (which inherits the primary while empty), otherwise the
 * primary slot.
 */
export function conversationDefault(
  assignment: MyModelAssignmentSchema | null | undefined,
  scheduleOwned: boolean,
): ModelDefault {
  if (!assignment) {
    return NO_DEFAULT;
  }
  if (scheduleOwned) {
    return {
      id: assignment.schedule_provider_config_id ?? assignment.chat_provider_config_id,
      label: assignment.schedule_provider_label ?? assignment.chat_provider_label,
      model: assignment.effective_schedule_model,
    };
  }
  return {
    id: assignment.chat_provider_config_id,
    label: assignment.chat_provider_label,
    model: assignment.effective_chat_model,
  };
}

/** The selectable endpoints, deduplicated by id in their server order. */
export function choiceOptions(
  assignment: MyModelAssignmentSchema | null | undefined,
): ModelChoiceOption[] {
  const seen = new Set<number>();
  const options: ModelChoiceOption[] = [];
  for (const endpoint of assignment?.selectable_endpoints ?? []) {
    if (seen.has(endpoint.id)) {
      continue;
    }
    seen.add(endpoint.id);
    options.push({ id: endpoint.id, label: endpoint.label, model: endpoint.model || null });
  }
  return options;
}

/**
 * Show the picker when there are at least two distinct choices (Default
 * counts as the same choice as the option it resolves to), or whenever a
 * choice is stored, so the person can always return to Default.
 */
export function pickerVisible(
  options: readonly ModelChoiceOption[],
  value: number | null,
  defaultId: number | null,
): boolean {
  if (value !== null) {
    return true;
  }
  const ids = new Set(options.map((option) => option.id));
  const choices = ids.size + (defaultId !== null && ids.has(defaultId) ? 0 : 1);
  return choices >= 2;
}

/** What the stored choice resolves to among the options. */
export type ResolvedChoice =
  | { readonly kind: "default"; readonly endpoint: ModelDefault }
  | { readonly kind: "chosen"; readonly option: ModelChoiceOption }
  | { readonly kind: "unavailable"; readonly id: number };

export function resolveChoice(
  options: readonly ModelChoiceOption[],
  value: number | null,
  fallback: ModelDefault,
): ResolvedChoice {
  if (value === null) {
    return { kind: "default", endpoint: fallback };
  }
  const option = options.find((item) => item.id === value);
  return option ? { kind: "chosen", option } : { kind: "unavailable", id: value };
}

/** The endpoint that answers next: the choice when usable, otherwise Default. */
export function endpointInUse(
  resolved: ResolvedChoice,
): { readonly label: string | null; readonly model: string | null } {
  if (resolved.kind === "chosen") {
    return { label: resolved.option.label, model: resolved.option.model };
  }
  if (resolved.kind === "default") {
    return { label: resolved.endpoint.label, model: resolved.endpoint.model };
  }
  return { label: null, model: null };
}

/** The picker button's text, before translation. */
export type ButtonText =
  | { readonly kind: "default"; readonly label: string | null }
  | { readonly kind: "chosen"; readonly label: string }
  | { readonly kind: "unavailable"; readonly label: string };

/**
 * `unavailableLabel` names a stored choice that is no longer selectable (the
 * conversation's last recorded model, for example); without one the endpoint
 * id stands in.
 */
export function buttonText(
  resolved: ResolvedChoice,
  unavailableLabel: string | null = null,
): ButtonText {
  switch (resolved.kind) {
    case "default":
      return { kind: "default", label: resolved.endpoint.label };
    case "chosen":
      return { kind: "chosen", label: resolved.option.label };
    case "unavailable":
      return { kind: "unavailable", label: unavailableLabel || `#${resolved.id}` };
  }
}

/** One menu row, before translation. */
export type MenuEntry =
  | {
      readonly kind: "default";
      readonly checked: boolean;
      readonly detail: string | null;
    }
  | {
      readonly kind: "option";
      readonly id: number;
      readonly checked: boolean;
      readonly label: string;
      readonly detail: string | null;
    }
  | { readonly kind: "unavailable"; readonly id: number; readonly label: string };

function joinDetail(parts: readonly (string | null)[]): string | null {
  const text = parts.filter((part): part is string => Boolean(part)).join(" · ");
  return text.length > 0 ? text : null;
}

/** Default first, then each option, then the stored choice if it is unavailable. */
export function menuEntries(
  options: readonly ModelChoiceOption[],
  value: number | null,
  fallback: ModelDefault,
  unavailableLabel: string | null = null,
): MenuEntry[] {
  const entries: MenuEntry[] = [
    {
      kind: "default",
      checked: value === null,
      detail: joinDetail([fallback.label, fallback.model]),
    },
  ];
  for (const option of options) {
    entries.push({
      kind: "option",
      id: option.id,
      checked: value === option.id,
      label: option.label,
      detail: option.model,
    });
  }
  const resolved = resolveChoice(options, value, fallback);
  if (resolved.kind === "unavailable") {
    entries.push({
      kind: "unavailable",
      id: resolved.id,
      label: unavailableLabel || `#${resolved.id}`,
    });
  }
  return entries;
}

/** The create payload's endpoint field: only a real choice is sent. */
export function createEndpointField(
  pending: number | null,
): { readonly chat_endpoint_id?: number } {
  return pending === null ? {} : { chat_endpoint_id: pending };
}
