// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { translate } from "../../i18n";
import {
  BASE_URL_REQUIRED_PROVIDERS,
  autofillVendorFields,
  endpointExample,
  regionFor,
  vendorPreset,
  type AutofillField,
} from "./endpoint-examples";
import { providerDisplayName } from "./settings-utils";

describe("chat endpoint examples", () => {
  test("OpenAI-compatible shows a local server example and Ollama in help", () => {
    const example = endpointExample("openai-compatible");
    expect(translate("en", example.nameKey)).toBe("Local vLLM");
    expect(example.model).toBe("qwen3-32b");
    // eslint-disable-next-line sonarjs/no-clear-text-protocols
    expect(example.baseUrl).toBe("http://192.168.1.20:8000/v1");
    expect(example.baseUrlHelp).not.toBeNull();
    const help = example.baseUrlHelp!;
    expect(translate("en", help.key, help.values)).toBe(
      "Required: the server's OpenAI-compatible API root, e.g. a vLLM server on your network or Ollama at http://localhost:11434/v1. Mistral and Z.ai have their own kinds.",
    );
  });

  test("OpenAI-compatible (Responses) shows a generic Responses server", () => {
    const example = endpointExample("openai-responses");
    expect(example.baseUrl).toBe("https://api.example.com/v1");
    expect(example.model).toBe("gpt-oss-120b");
    const help = example.baseUrlHelp!;
    expect(translate("en", help.key, help.values)).toContain(
      "/responses",
    );
    expect(translate("en", help.key, help.values)).toContain(
      "https://api.example.com/v1",
    );
  });

  test("model ids and URLs stay untranslated in Chinese help", () => {
    const help = endpointExample("openai-compatible").baseUrlHelp!;
    for (const locale of ["zh-TW", "zh-CN"] as const) {
      const text = translate(locale, help.key, help.values);
      expect(text).toContain("http://localhost:11434/v1");
      expect(text).not.toBe(translate("en", help.key, help.values));
    }
  });

  test("a kind with a default origin keeps the plain examples", () => {
    const example = endpointExample("anthropic");
    expect(example.model).toBe("claude-haiku-5-5");
    expect(example.baseUrl).toBeNull();
    expect(example.baseUrlHelp).toBeNull();
    expect(example.nameKey).toBe("settings.providers.endpoint.namePlaceholder");
    expect(endpointExample("deepseek").model).toBe("deepseek-flash");
    expect(endpointExample("mistral").model).toBe("mistral-5-flash");
    expect(endpointExample("zai").model).toBe("glm-5.3-flash");
    expect(endpointExample("mistral").baseUrlHelp).toBeNull();
  });

  test("both OpenAI-compatible kinds require a base URL", () => {
    expect([...BASE_URL_REQUIRED_PROVIDERS].sort()).toEqual([
      "openai-compatible",
      "openai-responses",
    ]);
    expect(BASE_URL_REQUIRED_PROVIDERS.has("openai")).toBe(false);
  });
});

describe("provider select labels", () => {
  test("the Responses kind has its own label in every locale", () => {
    expect(translate("en", "settings.utils.providerOpenAiResponses")).toBe(
      "OpenAI-compatible (Responses)",
    );
    expect(translate("zh-TW", "settings.utils.providerOpenAiResponses")).toBe(
      "OpenAI 相容（Responses）",
    );
    expect(translate("zh-CN", "settings.utils.providerOpenAiResponses")).toBe(
      "OpenAI 兼容（Responses）",
    );
  });

  test("the select names both OpenAI-compatible kinds apart", () => {
    for (const locale of ["en", "zh-TW", "zh-CN"] as const) {
      expect(translate(locale, "settings.utils.providerOpenAiResponses")).not.toBe(
        translate(locale, "settings.utils.providerOpenAiCompatible"),
      );
    }
    expect(translate("en", "settings.utils.providerOpenAiCompatible")).toBe(
      "OpenAI-compatible",
    );
  });
});

describe("vendor kind autofill", () => {
  const blank = { label: "", baseUrl: "", effort: "", maxOutput: "" };
  const none: ReadonlySet<AutofillField> = new Set();

  test("a new Mistral endpoint starts from the vendor defaults", () => {
    const { values, filled } = autofillVendorFields("mistral", blank, none);
    expect(values).toEqual({
      label: "Mistral",
      baseUrl: "https://api.mistral.ai",
      effort: "",
      maxOutput: "",
    });
    expect(filled).toEqual({ label: "Mistral", baseUrl: "https://api.mistral.ai" });
  });

  test("a new Z.ai endpoint gets GLM's documented effort and output cap", () => {
    const { values } = autofillVendorFields("zai", blank, none);
    expect(values).toEqual({
      label: "GLM",
      baseUrl: "https://api.z.ai/api/paas/v4",
      effort: "max",
      maxOutput: "131072",
    });
  });

  test("a typed value is never overwritten, even when it is empty", () => {
    const touched: ReadonlySet<AutofillField> = new Set(["label", "maxOutput"]);
    const { values } = autofillVendorFields(
      "zai",
      { label: "Family GLM", baseUrl: "", effort: "", maxOutput: "" },
      touched,
    );
    expect(values.label).toBe("Family GLM");
    expect(values.maxOutput).toBe("");
    expect(values.baseUrl).toBe("https://api.z.ai/api/paas/v4");
  });

  test("a saved endpoint's values stay when its kind changes", () => {
    const saved = {
      label: "Mistral via gateway",
      baseUrl: "https://api.mistral.ai/v1",
      effort: "high",
      maxOutput: "8192",
    };
    expect(autofillVendorFields("mistral", saved, none).values).toEqual(saved);
  });

  test("switching kinds replaces only what autofill wrote", () => {
    const first = autofillVendorFields("zai", blank, none);
    const typed = { ...first.values, label: "My GLM" };
    const touched: ReadonlySet<AutofillField> = new Set(["label"]);
    const second = autofillVendorFields("mistral", typed, touched, first.filled);
    expect(second.values).toEqual({
      label: "My GLM",
      baseUrl: "https://api.mistral.ai",
      effort: "",
      maxOutput: "",
    });
    // A kind without starting values clears the vendor URL autofill wrote.
    const third = autofillVendorFields("deepseek", second.values, touched, second.filled);
    expect(third.values.baseUrl).toBe("");
    expect(third.values.label).toBe("My GLM");
    expect(third.filled).toEqual({});
  });

  test("Z.ai offers the international and mainland China regions", () => {
    const preset = vendorPreset("zai")!;
    expect(preset.regions.map((region) => region.baseUrl)).toEqual([
      "https://api.z.ai/api/paas/v4",
      "https://open.bigmodel.cn/api/paas/v4",
    ]);
    expect(regionFor(preset, "")?.id).toBe("international");
    expect(regionFor(preset, "https://open.bigmodel.cn/api/paas/v4/")?.id).toBe("china");
    expect(regionFor(preset, "https://gateway.example.com/v4")).toBeNull();
    for (const region of preset.regions) {
      expect(region.apiKeyUrl.startsWith("https://")).toBe(true);
      expect(translate("zh-TW", region.labelKey)).not.toBe(translate("en", region.labelKey));
    }
    expect(vendorPreset("mistral")!.regions[0]!.apiKeyUrl).toBe(
      "https://console.mistral.ai/api-keys",
    );
    expect(vendorPreset("openai-compatible")).toBeNull();
  });

  test("vendor names are not translated", () => {
    expect(providerDisplayName("mistral")).toBe("Mistral");
    expect(providerDisplayName("zai")).toBe("Z.ai (GLM)");
    for (const locale of ["en", "zh-TW", "zh-CN"] as const) {
      expect(
        translate(locale, "settings.providers.vendor.apiKeyLink", { vendor: "Mistral" }),
      ).toContain("Mistral");
      expect(translate(locale, "settings.providers.vendor.reasoningLive").length).toBeGreaterThan(0);
    }
  });
});
