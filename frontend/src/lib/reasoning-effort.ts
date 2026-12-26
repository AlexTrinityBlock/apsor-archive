/**
 * Reasoning-effort options for one AI endpoint's provider kind and model.
 *
 * The preset catalog is backend-owned (`GET /model-catalog/reasoning-efforts`)
 * and is the single source of truth: each preset names the provider kinds it
 * applies to, a model-id pattern, and the documented effort values in order.
 * The first matching preset wins. A known model gets a closed dropdown; an
 * unknown model keeps a free-text effort (with a few suggestions).
 *
 * `normalizeModelId` mirrors `normalize_model_id` in
 * `backend/app/module/knowledge/domain/effort_preset_domain.py` exactly.
 */

/** The catalog fields this helper reads; the generated schema satisfies it. */
export interface EffortPreset {
  readonly key: string;
  readonly family: string;
  readonly providers: readonly string[];
  readonly pattern: string;
  readonly efforts: readonly string[];
  readonly provider_default: string | null;
  readonly recommended: string | null;
  readonly source_url: string;
}

export interface EffortCatalog {
  readonly items: readonly EffortPreset[];
  readonly omit_disables_thinking: readonly string[];
}

/** One dropdown entry; `value` `""` omits the field. */
export interface EffortOption {
  readonly value: string;
  readonly recommended: boolean;
  readonly providerDefault: boolean;
}

export type EffortChoice =
  | {
      /** A known model: only `options` are valid. */
      readonly kind: "preset";
      readonly preset: EffortPreset;
      readonly options: readonly EffortOption[];
      /** On this provider kind an omitted effort turns thinking off. */
      readonly omitDisablesThinking: boolean;
    }
  | {
      /** An unknown model: any 1..32 character value, or empty. */
      readonly kind: "free";
      readonly suggestions: readonly string[];
      readonly omitDisablesThinking: boolean;
    };

const FREE_TEXT_SUGGESTIONS: Readonly<Record<string, readonly string[]>> = {
  anthropic: ["low", "medium", "high", "xhigh", "max"],
  deepseek: ["low", "medium", "high", "max"],
  gemini: ["minimal", "low", "medium", "high", "xhigh"],
  mistral: ["none", "low", "medium", "high"],
  // GLM: "disabled" / "enabled" switch thinking; a depth implies "enabled".
  zai: ["disabled", "enabled", "low", "high", "max"],
  "openai-compatible": [
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
  ],
};

/** Suggested efforts for an unknown model of one provider kind. */
export function effortSuggestions(provider: string): readonly string[] {
  return (
    FREE_TEXT_SUGGESTIONS[provider] ?? FREE_TEXT_SUGGESTIONS["openai-compatible"]
  );
}

/** The id a preset pattern is matched against (see the backend twin). */
export function normalizeModelId(provider: string, model: string): string {
  let name = model.trim().toLowerCase();
  const slash = name.lastIndexOf("/");
  if (slash >= 0) {
    name = name.slice(slash + 1);
  }
  if (provider === "anthropic") {
    const start = name.indexOf("claude-");
    if (start > 0) {
      name = name.slice(start);
    }
  }
  return name;
}

const compiled = new Map<string, RegExp | null>();

function fullMatch(pattern: string, value: string): boolean {
  let expression = compiled.get(pattern);
  if (expression === undefined) {
    try {
      // The patterns come from the backend-owned preset catalog, not users.
      // eslint-disable-next-line security/detect-non-literal-regexp
      expression = new RegExp(`^(?:${pattern})$`);
    } catch {
      expression = null;
    }
    compiled.set(pattern, expression);
  }
  return expression !== null && expression.test(value);
}

/** The first preset for this provider kind and model, or `null`. */
export function matchEffortPreset(
  presets: readonly EffortPreset[],
  provider: string,
  model: string,
): EffortPreset | null {
  if (model.trim().length === 0) {
    return null;
  }
  const name = normalizeModelId(provider, model);
  return (
    presets.find(
      (preset) =>
        preset.providers.includes(provider) && fullMatch(preset.pattern, name),
    ) ?? null
  );
}

/** The effort choice the endpoint editor renders for a provider and model. */
export function effortChoice(
  catalog: EffortCatalog | undefined,
  provider: string,
  model: string,
): EffortChoice {
  const omitDisablesThinking =
    catalog?.omit_disables_thinking.includes(provider) ?? provider === "deepseek";
  const preset = catalog
    ? matchEffortPreset(catalog.items, provider, model)
    : null;
  if (preset === null) {
    return {
      kind: "free",
      suggestions: effortSuggestions(provider),
      omitDisablesThinking,
    };
  }
  const options: EffortOption[] = [
    { value: "", recommended: preset.recommended === null, providerDefault: false },
    ...preset.efforts.map((value) => ({
      value,
      recommended: value === preset.recommended,
      providerDefault: value === preset.provider_default,
    })),
  ];
  return { kind: "preset", preset, options, omitDisablesThinking };
}

/** Whether `effort` (trimmed) is a valid choice. */
export function effortIsValid(choice: EffortChoice, effort: string): boolean {
  const value = effort.trim();
  if (choice.kind === "free") {
    return value.length <= 32;
  }
  return choice.options.some((option) => option.value === value);
}

/**
 * The effort to keep after the provider or model changed: the current value
 * when it is still valid, else the preset's recommended value (or omit).
 */
export function reconcileEffort(choice: EffortChoice, effort: string): string {
  if (effortIsValid(choice, effort)) {
    return effort;
  }
  return choice.kind === "preset" ? (choice.preset.recommended ?? "") : effort;
}
