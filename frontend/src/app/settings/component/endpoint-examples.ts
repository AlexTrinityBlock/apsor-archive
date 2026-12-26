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
  openai: "gpt-5.5",
};

/** The editor's examples for one chat provider kind. */
export function endpointExample(provider: string): EndpointExample {
  if (provider === "openai-compatible") {
    return {
      nameKey: "settings.providers.endpoint.compatibleNamePlaceholder",
      model: "glm-5.3-flash",
      baseUrl: "https://api.z.ai/api/paas/v4",
      baseUrlHelp: {
        key: "settings.providers.baseUrlHelpCompatible",
        values: { model: "mistral-5-flash", url: "https://api.mistral.ai/v1" },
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
