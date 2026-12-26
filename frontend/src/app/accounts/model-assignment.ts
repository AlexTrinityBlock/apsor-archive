/**
 * Pure rules behind the Model assignment dialog: the slot selection, its
 * inheritance, the selectable-endpoints checklist, and the PUT payload.
 * React-free so they are unit-tested without a DOM.
 */

import type {
  ChatEndpointSchema,
  ModelAssignmentSchema,
  ModelAssignmentUpdateSchema,
} from "../generated-apis-types/schemas";

/** The six endpoint pickers. */
export type Connection =
  | "primary"
  | "primaryBackup"
  | "schedule"
  | "scheduleBackup"
  | "auxiliary"
  | "auxiliaryBackup";

/** Each slot followed by its backup, in the order they are shown. */
export const CONNECTIONS: readonly Connection[] = [
  "primary",
  "primaryBackup",
  "schedule",
  "scheduleBackup",
  "auxiliary",
  "auxiliaryBackup",
];

/** Stored endpoint ids as select values; an empty slot is "". */
export type Selection = Readonly<Record<Connection, string>>;

/**
 * Warnings that only describe how an empty slot inherits. The dialog shows
 * inheritance beside the slot, so these never count as something to fix.
 */
export const INFORMATIONAL_WARNINGS: ReadonlySet<string> = new Set([
  "aux_inherited_from_primary",
  "schedule_inherited_from_primary",
]);

/** The most extra endpoints one account may be granted (the backend's limit). */
export const MAX_GRANTED_ENDPOINTS = 50;

function idText(value: number | null): string {
  return value === null ? "" : String(value);
}

function idOrNull(value: string): number | null {
  return value.length > 0 ? Number(value) : null;
}

/** The stored endpoint ids; an inherited slot is stored as NULL ("" here). */
export function initialSelection(assignment: ModelAssignmentSchema): Selection {
  return {
    primary: idText(assignment.chat_provider_config_id),
    primaryBackup: idText(assignment.chat_backup_provider_config_id),
    schedule: idText(assignment.schedule_provider_config_id),
    scheduleBackup: idText(assignment.schedule_backup_provider_config_id),
    auxiliary: idText(assignment.aux_provider_config_id),
    auxiliaryBackup: idText(assignment.aux_backup_provider_config_id),
  };
}

/** The label a stored endpoint keeps after it left the usable list. */
export function storedLabel(
  assignment: ModelAssignmentSchema,
  connection: Connection,
): string | null {
  switch (connection) {
    case "primary":
      return assignment.chat_provider_label;
    case "primaryBackup":
      return assignment.chat_backup_provider_label;
    case "schedule":
      return assignment.schedule_provider_label;
    case "scheduleBackup":
      return assignment.schedule_backup_provider_label;
    case "auxiliary":
      return assignment.aux_provider_label;
    case "auxiliaryBackup":
      return assignment.aux_backup_provider_label;
  }
}

/**
 * The connection an empty slot inherits from: auxiliary and schedule inherit
 * the primary; their backups inherit the primary backup only while the slot
 * itself inherits. Otherwise an empty slot is simply unset.
 */
export function inheritsFrom(
  selection: Selection,
  connection: Connection,
): Connection | null {
  switch (connection) {
    case "auxiliary":
    case "schedule":
      return "primary";
    case "auxiliaryBackup":
      return selection.auxiliary.length === 0 ? "primaryBackup" : null;
    case "scheduleBackup":
      return selection.schedule.length === 0 ? "primaryBackup" : null;
    default:
      return null;
  }
}

/** Every endpoint id the draft selection assigns to a slot or backup. */
export function assignedIds(selection: Selection): ReadonlySet<number> {
  const ids = new Set<number>();
  for (const connection of CONNECTIONS) {
    const id = idOrNull(selection[connection]);
    if (id !== null) {
      ids.add(id);
    }
  }
  return ids;
}

/** One row of the selectable-endpoints checklist. */
export interface SelectableRow {
  readonly id: number;
  /** The usable endpoint, or undefined when only the stored grant remains. */
  readonly endpoint: ChatEndpointSchema | undefined;
  /** A stored grant whose endpoint is no longer usable. */
  readonly unavailable: boolean;
  /** Assigned to a slot above: always selectable, shown checked and locked. */
  readonly assigned: boolean;
  readonly checked: boolean;
}

/**
 * The checklist: every usable endpoint, then every stored grant that is no
 * longer usable (checked and uncheckable, never newly checkable).
 */
export function selectableRows(
  usable: readonly ChatEndpointSchema[],
  granted: ReadonlySet<number>,
  storedGrants: readonly number[],
  selection: Selection,
): SelectableRow[] {
  const assigned = assignedIds(selection);
  const rows: SelectableRow[] = usable.map((endpoint) => ({
    id: endpoint.id,
    endpoint,
    unavailable: false,
    assigned: assigned.has(endpoint.id),
    checked: assigned.has(endpoint.id) || granted.has(endpoint.id),
  }));
  const usableIds = new Set(usable.map((endpoint) => endpoint.id));
  for (const id of storedGrants) {
    if (usableIds.has(id) || !granted.has(id)) {
      continue;
    }
    rows.push({
      id,
      endpoint: undefined,
      unavailable: true,
      assigned: assigned.has(id),
      checked: true,
    });
  }
  return rows;
}

/** The grants to send: checked rows not already assigned to a slot, in a stable order. */
export function grantedPayload(
  granted: ReadonlySet<number>,
  selection: Selection,
): number[] {
  const assigned = assignedIds(selection);
  return [...granted].filter((id) => !assigned.has(id)).sort((a, b) => a - b);
}

/** The full-replacement PUT body. */
export function assignmentPayload(
  selection: Selection,
  threshold: number | null,
  granted: ReadonlySet<number>,
): ModelAssignmentUpdateSchema {
  return {
    chat_provider_config_id: Number(selection.primary),
    chat_backup_provider_config_id: idOrNull(selection.primaryBackup),
    schedule_provider_config_id: idOrNull(selection.schedule),
    schedule_backup_provider_config_id: idOrNull(selection.scheduleBackup),
    aux_provider_config_id: idOrNull(selection.auxiliary),
    aux_backup_provider_config_id: idOrNull(selection.auxiliaryBackup),
    granted_endpoint_ids: grantedPayload(granted, selection),
    compaction_threshold_tokens: threshold,
  };
}

/**
 * Up to `limit` labels of the account's extra selectable endpoints (grants
 * not already in a slot), plus how many more there are.
 */
export function selectableSummary(
  assignment: ModelAssignmentSchema,
  labelOf: (id: number) => string | null,
  limit = 3,
): { readonly labels: readonly string[]; readonly more: number } {
  const assigned = assignedIds(initialSelection(assignment));
  const extra = assignment.granted_endpoint_ids.filter((id) => !assigned.has(id));
  const labels = extra.slice(0, limit).map((id) => labelOf(id) ?? `#${id}`);
  return { labels, more: Math.max(0, extra.length - limit) };
}
