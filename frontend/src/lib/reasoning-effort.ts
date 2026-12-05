/**
 * Reasoning-effort suggestions per chat provider kind.
 *
 * Effort is free text everywhere (endpoint defaults and account overrides);
 * these lists only feed datalists and are never a closed set.
 */
const EFFORT_SUGGESTIONS: Readonly<Record<string, readonly string[]>> = {
  anthropic: ["low", "medium", "high", "xhigh", "max"],
  deepseek: ["low", "high", "max", "none"],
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

/** Suggested efforts for one provider kind; unknown kinds get the widest list. */
export function effortSuggestions(provider: string): readonly string[] {
  return EFFORT_SUGGESTIONS[provider] ?? EFFORT_SUGGESTIONS["openai-compatible"];
}
