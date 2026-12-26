import type { TranslationKey } from "../../i18n";

/**
 * Example values the chat endpoint editor shows as placeholders, per provider
 * kind. Names are interface copy (translated); model ids and URLs are real
 * identifiers and are never translated.
 */
export interface EndpointExample {
  /** The AI endpoint name placeholder. */
  readonly nameKey: TranslationKey;
  /** The model id placeholder. */
  readonly model: string;
  /** The base URL placeholder for a kind without a default origin. */
  readonly baseUrl: string | null;
  /** Help under the base URL field for a kind that requires one. */
  readonly baseUrlHelp: {
    readonly key: TranslationKey;
    readonly values: Readonly<Record<string, string>>;
  } | null;
}

/** Provider kinds whose chat endpoint must name its own base URL. */
export const BASE_URL_REQUIRED_PROVIDERS: ReadonlySet<string> = new Set([
  "openai-compatible",
  "openai-responses",
]);

const GENERIC_BASE_URL = "https://api.example.com/v1";

const EXAMPLE_MODELS: Readonly<Record<string, string>> = {
  anthropic: "claude-haiku-5-5",
  deepseek: "deepseek-flash",
  gemini: "gemini-4-carbon",
  mistral: "mistral-5-flash",
  openai: "gpt-5.5",
  zai: "glm-5.3-flash",
};

/** Where an OpenAI-compatible example points: a server on the home network. */
// A home-network server usually has no TLS; this is only a placeholder.
// eslint-disable-next-line sonarjs/no-clear-text-protocols
const LOCAL_SERVER_BASE_URL = "http://192.168.1.20:8000/v1";
const OLLAMA_BASE_URL = "http://localhost:11434/v1";

/** The editor's examples for one chat provider kind. */
export function endpointExample(provider: string): EndpointExample {
  if (provider === "openai-compatible") {
    return {
      nameKey: "settings.providers.endpoint.compatibleNamePlaceholder",
      model: "qwen3-32b",
      baseUrl: LOCAL_SERVER_BASE_URL,
      baseUrlHelp: {
        key: "settings.providers.baseUrlHelpCompatible",
        values: { url: OLLAMA_BASE_URL },
      },
    };
  }
  if (provider === "openai-responses") {
    return {
      nameKey: "settings.providers.endpoint.responsesNamePlaceholder",
      model: "gpt-oss-120b",
      baseUrl: GENERIC_BASE_URL,
      baseUrlHelp: {
        key: "settings.providers.baseUrlHelpResponses",
        values: { path: "/responses", url: GENERIC_BASE_URL },
      },
    };
  }
  return {
    nameKey: "settings.providers.endpoint.namePlaceholder",
    model: EXAMPLE_MODELS[provider] ?? "deepseek-flash",
    baseUrl: null,
    baseUrlHelp: null,
  };
}

/** One selectable API region of a vendor (for example Z.ai's two platforms). */
export interface EndpointRegion {
  readonly id: string;
  readonly labelKey: TranslationKey;
  readonly baseUrl: string;
  /** The vendor's own page for creating an API key in this region. */
  readonly apiKeyUrl: string;
}

/**
 * The values a new endpoint of a native vendor kind starts from. Vendor names,
 * model ids, and URLs are identifiers and are never translated.
 */
export interface VendorEndpointPreset {
  readonly label: string;
  readonly model: string;
  /** The vendor's documented default effort for `model`; empty omits it. */
  readonly reasoningEffort: string;
  /** The model's documented maximum output, when it fits the 256–131,072 field. */
  readonly maxOutputTokens: number | null;
  /** The first region is the default. */
  readonly regions: readonly EndpointRegion[];
}

const VENDOR_PRESETS: Readonly<Record<string, VendorEndpointPreset>> = {
  // https://docs.mistral.ai/models/ : mistral-5-flash documents no effort
  // values and a 256K output, above the field's range, so both stay blank.
  mistral: {
    label: "Mistral",
    model: "mistral-5-flash",
    reasoningEffort: "",
    maxOutputTokens: null,
    regions: [
      {
        id: "global",
        labelKey: "settings.providers.vendor.regionGlobal",
        baseUrl: "https://api.mistral.ai",
        apiKeyUrl: "https://console.mistral.ai/api-keys",
      },
    ],
  },
  // https://docs.z.ai/api-reference/llm/chat-completion : reasoning_effort
  // defaults to max, and every model's maximum output is 128K.
  zai: {
    label: "GLM",
    model: "glm-5.3-flash",
    reasoningEffort: "max",
    maxOutputTokens: 131072,
    regions: [
      {
        id: "international",
        labelKey: "settings.providers.vendor.regionInternational",
        baseUrl: "https://api.z.ai/api/paas/v4",
        apiKeyUrl: "https://z.ai/manage-apikey/apikey-list",
      },
      {
        id: "china",
        labelKey: "settings.providers.vendor.regionChina",
        baseUrl: "https://open.bigmodel.cn/api/paas/v4",
        apiKeyUrl: "https://open.bigmodel.cn/usercenter/apikeys",
      },
    ],
  },
};

/** The starting values of a native vendor kind, or `null` for other kinds. */
export function vendorPreset(provider: string): VendorEndpointPreset | null {
  return VENDOR_PRESETS[provider] ?? null;
}

/** The region whose base URL `baseUrl` names; blank means the default region. */
export function regionFor(
  preset: VendorEndpointPreset,
  baseUrl: string,
): EndpointRegion | null {
  let trimmed = baseUrl.trim();
  while (trimmed.endsWith("/")) {
    trimmed = trimmed.slice(0, -1);
  }
  if (trimmed.length === 0) {
    return preset.regions[0] ?? null;
  }
  return preset.regions.find((region) => region.baseUrl === trimmed) ?? null;
}

/** The editor fields autofill may set (the model follows its own rule). */
export interface AutofillFields {
  readonly label: string;
  readonly baseUrl: string;
  readonly effort: string;
  readonly maxOutput: string;
}

export type AutofillField = keyof AutofillFields;

const AUTOFILL_FIELDS: readonly AutofillField[] = [
  "label",
  "baseUrl",
  "effort",
  "maxOutput",
];

export interface AutofillResult {
  readonly values: AutofillFields;
  /** The values this autofill wrote, so a later kind change may replace them. */
  readonly filled: Readonly<Partial<AutofillFields>>;
}

/**
 * Fill a draft's fields with a provider kind's starting values.
 *
 * Only an empty field, or one still holding what an earlier autofill wrote
 * (`filled`), changes; a field the person typed into (`touched`) or a saved
 * endpoint's value never does. Moving to a kind without starting values
 * clears what an earlier autofill wrote, so one vendor's URL never stays on
 * another kind.
 */
export function autofillVendorFields(
  provider: string,
  current: AutofillFields,
  touched: ReadonlySet<AutofillField>,
  filled: Readonly<Partial<AutofillFields>> = {},
): AutofillResult {
  const preset = vendorPreset(provider);
  const proposed: AutofillFields | null =
    preset === null
      ? null
      : {
          label: preset.label,
          baseUrl: preset.regions[0]?.baseUrl ?? "",
          effort: preset.reasoningEffort,
          maxOutput:
            preset.maxOutputTokens === null ? "" : String(preset.maxOutputTokens),
        };
  const values: Record<AutofillField, string> = { ...current };
  const nextFilled: Partial<Record<AutofillField, string>> = {};
  for (const field of AUTOFILL_FIELDS) {
    const value = current[field];
    const autofilled = filled[field] !== undefined && filled[field] === value;
    if (touched.has(field) || (value.trim().length > 0 && !autofilled)) {
      continue;
    }
    const next = proposed?.[field] ?? "";
    values[field] = next;
    if (next.length > 0) {
      nextFilled[field] = next;
    }
  }
  return { values, filled: nextFilled };
}
