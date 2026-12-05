/**
 * Pure helpers for one account connection (a slot or its backup) that may
 * follow its AI endpoint's defaults.
 *
 * Server contract: a slot whose stored model is `null` uses the endpoint's
 * model, and a `null` effort uses the endpoint's default effort; an explicit
 * value overrides it and an effort of `""` omits the field. The dialog keeps
 * one "use endpoint defaults" switch per connection: on sends `null` for both,
 * off sends the typed values.
 */

/** The endpoint fields a connection can inherit. */
export interface EndpointDefaults {
  readonly model: string | null;
  readonly reasoning_effort?: string | null;
}

/** One connection in the dialog; an empty endpoint id means "none". */
export interface ConnectionFields {
  readonly endpointId: string;
  readonly model: string;
  readonly effort: string;
  readonly useDefaults: boolean;
}

/** The values actually sent for a connection; `""` effort means "omit". */
export interface EffectiveConnection {
  readonly model: string;
  readonly effort: string;
}

/** Resolve what a connection sends after endpoint defaults. */
export function effectiveConnection(
  fields: ConnectionFields,
  endpoint: EndpointDefaults | undefined,
): EffectiveConnection {
  const endpointModel = endpoint?.model ?? "";
  const endpointEffort = endpoint?.reasoning_effort ?? "";
  if (fields.useDefaults) {
    return { model: endpointModel.trim(), effort: endpointEffort.trim() };
  }
  const model = fields.model.trim();
  return {
    model: model.length > 0 ? model : endpointModel.trim(),
    effort: fields.effort.trim(),
  };
}

/** The `(model, effort)` pair to store; `null` follows the endpoint. */
export function connectionPayload(fields: ConnectionFields): {
  readonly model: string | null;
  readonly effort: string | null;
} {
  if (fields.useDefaults) {
    return { model: null, effort: null };
  }
  const model = fields.model.trim();
  return {
    model: model.length > 0 ? model : null,
    effort: fields.effort.trim(),
  };
}

/** Copy an endpoint's defaults into the editable fields (the pre-fill). */
export function prefillFromEndpoint(
  fields: ConnectionFields,
  endpoint: EndpointDefaults | undefined,
): ConnectionFields {
  return {
    ...fields,
    model: endpoint?.model ?? "",
    effort: endpoint?.reasoning_effort ?? "",
  };
}

/** A stored connection follows the endpoint when both fields are `null`. */
export function storedUsesDefaults(
  model: string | null,
  effort: string | null,
): boolean {
  return model === null && effort === null;
}

/** A stable comparison key for "did this connection change". */
export function connectionFingerprint(
  endpointId: string,
  effective: EffectiveConnection,
): string {
  return endpointId.length === 0
    ? ""
    : `${endpointId}|${effective.model}|${effective.effort}`;
}
