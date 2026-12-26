// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { translate } from "../../i18n";
import {
  BASE_URL_REQUIRED_PROVIDERS,
  endpointExample,
} from "./endpoint-examples";

describe("chat endpoint examples", () => {
  test("OpenAI-compatible shows a GLM example and a Mistral example in help", () => {
    const example = endpointExample("openai-compatible");
    expect(translate("en", example.nameKey)).toBe("GLM 5.3 Flash");
    expect(example.model).toBe("glm-5.3-flash");
    expect(example.baseUrl).toBe("https://api.z.ai/api/paas/v4");
    expect(example.baseUrlHelp).not.toBeNull();
    const help = example.baseUrlHelp!;
    expect(translate("en", help.key, help.values)).toBe(
      "Required: the server's OpenAI-compatible API root, e.g. Mistral: mistral-5-flash · https://api.mistral.ai/v1",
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
      expect(text).toContain("mistral-5-flash");
      expect(text).toContain("https://api.mistral.ai/v1");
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
