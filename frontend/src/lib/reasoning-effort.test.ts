// @ts-expect-error Bun provides this module at test time.
import { describe, expect, test } from "bun:test";

import {
  effortChoice,
  effortIsValid,
  effortSuggestions,
  matchEffortPreset,
  normalizeModelId,
  reconcileEffort,
  type EffortCatalog,
} from "./reasoning-effort";

// Patterns copied from backend/app/module/knowledge/domain/effort_preset_domain.py.
const CATALOG: EffortCatalog = {
  omit_disables_thinking: ["deepseek"],
  items: [
    {
      key: "claude-opus-5-5",
      family: "Claude Opus 5.5",
      providers: ["anthropic"],
      pattern: "claude-opus-5-5(?:[-@]\\d{8})?",
      efforts: ["low", "medium", "high", "xhigh", "max"],
      provider_default: "medium",
      recommended: "medium",
      source_url: "https://platform.claude.com/docs/en/build-with-claude/effort",
    },
    {
      key: "claude-no-effort",
      family: "Claude Sonnet 4.5 / Haiku 4.5 and older",
      providers: ["anthropic"],
      pattern:
        "claude-(?:sonnet-4-5|haiku-4-5|opus-4-1|opus-4|sonnet-4|3-\\S+)(?:[-@]\\d{8})?",
      efforts: [],
      provider_default: null,
      recommended: null,
      source_url: "https://platform.claude.com/docs/en/build-with-claude/effort",
    },
    {
      key: "deepseek-v4",
      family: "DeepSeek Flash / V4",
      providers: ["deepseek", "openai-compatible"],
      pattern: "deepseek-(?:flash|v4-pro|v4-flash)",
      efforts: ["low", "high", "max"],
      provider_default: "high",
      recommended: "high",
      source_url: "https://api-docs.deepseek.com/guides/thinking_mode",
    },
    {
      key: "gpt-5-5",
      family: "GPT-5.5",
      providers: ["deepseek", "openai-compatible"],
      pattern: "gpt-5\\.5(?:-[\\w.-]+)?",
      efforts: ["none", "low", "medium", "high", "xhigh"],
      provider_default: "medium",
      recommended: "medium",
      source_url: "https://developers.openai.com/api/docs/models/gpt-5.5",
    },
  ],
};

describe("normalizeModelId", () => {
  test("lower-cases and drops a gateway vendor prefix", () => {
    expect(normalizeModelId("openai-compatible", " OpenAI/GPT-5.5 ")).toBe(
      "gpt-5.5",
    );
  });

  test("drops a Bedrock prefix only on an Anthropic endpoint", () => {
    expect(normalizeModelId("anthropic", "us.anthropic.claude-opus-5-5")).toBe(
      "claude-opus-5-5",
    );
    expect(
      normalizeModelId("openai-compatible", "us.anthropic.claude-opus-5-5"),
    ).toBe("us.anthropic.claude-opus-5-5");
  });
});

describe("matchEffortPreset", () => {
  test("matches by provider kind and the full model id", () => {
    expect(
      matchEffortPreset(CATALOG.items, "anthropic", "claude-opus-5-5")?.key,
    ).toBe("claude-opus-5-5");
    expect(
      matchEffortPreset(CATALOG.items, "anthropic", "claude-opus-5-5-20260401")
        ?.key,
    ).toBe("claude-opus-5-5");
    expect(
      matchEffortPreset(CATALOG.items, "deepseek", "deepseek-flash")?.key,
    ).toBe("deepseek-v4");
  });

  test("never matches a partial id or another provider kind", () => {
    expect(
      matchEffortPreset(CATALOG.items, "anthropic", "claude-opus-5-5x"),
    ).toBeNull();
    expect(
      matchEffortPreset(CATALOG.items, "anthropic", "deepseek-flash"),
    ).toBeNull();
    expect(matchEffortPreset(CATALOG.items, "deepseek", "")).toBeNull();
  });
});

describe("effortChoice", () => {
  test("a known model offers omit plus its documented values", () => {
    const choice = effortChoice(CATALOG, "anthropic", "claude-opus-5-5");
    expect(choice.kind).toBe("preset");
    if (choice.kind !== "preset") {
      return;
    }
    expect(choice.options.map((option) => option.value)).toEqual([
      "",
      "low",
      "medium",
      "high",
      "xhigh",
      "max",
    ]);
    expect(choice.options.find((option) => option.recommended)?.value).toBe(
      "medium",
    );
    expect(choice.omitDisablesThinking).toBe(false);
  });

  test("a model without effort support offers only omit", () => {
    const choice = effortChoice(CATALOG, "anthropic", "claude-haiku-4-5");
    expect(choice.kind).toBe("preset");
    if (choice.kind === "preset") {
      expect(choice.options.map((option) => option.value)).toEqual([""]);
    }
  });

  test("DeepSeek omits by turning thinking off", () => {
    const choice = effortChoice(CATALOG, "deepseek", "deepseek-flash");
    expect(choice.omitDisablesThinking).toBe(true);
  });

  test("an unknown model is free text with suggestions", () => {
    const choice = effortChoice(CATALOG, "openai-compatible", "my-local-model");
    expect(choice.kind).toBe("free");
    expect(effortIsValid(choice, "whatever")).toBe(true);
    expect(effortIsValid(choice, "x".repeat(33))).toBe(false);
  });

  test("without a loaded catalog every model is free text", () => {
    expect(effortChoice(undefined, "anthropic", "claude-opus-5-5").kind).toBe(
      "free",
    );
  });
});

describe("validation and reconciliation", () => {
  test("only documented values are valid for a known model", () => {
    const choice = effortChoice(CATALOG, "deepseek", "deepseek-flash");
    expect(effortIsValid(choice, "high")).toBe(true);
    expect(effortIsValid(choice, "")).toBe(true);
    expect(effortIsValid(choice, "medium")).toBe(false);
  });

  test("switching models keeps a valid effort and otherwise recommends", () => {
    const opus = effortChoice(CATALOG, "anthropic", "claude-opus-5-5");
    expect(reconcileEffort(opus, "xhigh")).toBe("xhigh");
    const deepseek = effortChoice(CATALOG, "deepseek", "deepseek-flash");
    expect(reconcileEffort(deepseek, "xhigh")).toBe("high");
    const haiku45 = effortChoice(CATALOG, "anthropic", "claude-haiku-4-5");
    expect(reconcileEffort(haiku45, "high")).toBe("");
    const unknown = effortChoice(CATALOG, "openai-compatible", "custom");
    expect(reconcileEffort(unknown, "turbo")).toBe("turbo");
  });

  test("free-text suggestions stay per provider kind", () => {
    expect(effortSuggestions("anthropic")).toContain("xhigh");
    expect(effortSuggestions("something-else")).toContain("minimal");
  });
});
