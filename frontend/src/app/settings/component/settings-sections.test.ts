// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  parseSettingsSectionHash,
  selectSettingsSections,
  settingsSectionFromHash,
} from "./settings-sections";

describe("settings sections", () => {
  test("Appearance is its own tab, after Language, for every account", () => {
    const personal = selectSettingsSections(false).map((section) => section.id);
    expect(personal).toEqual([
      "settings-frequent-prompts",
      "settings-model",
      "settings-language",
      "settings-appearance",
    ]);
    const root = selectSettingsSections(true);
    expect(root).toHaveLength(10);
    expect(root.at(-2)?.id).toBe("settings-language");
    expect(root.at(-1)).toEqual({
      id: "settings-appearance",
      labelKey: "core.settingsNav.appearance",
      index: "10",
    });
  });

  test("the appearance hash deep-links for root and normal accounts", () => {
    expect(settingsSectionFromHash("#settings-appearance")).toBe("settings-appearance");
    expect(parseSettingsSectionHash("#settings-appearance", false)).toBe("settings-appearance");
    expect(parseSettingsSectionHash("#settings-appearance", true)).toBe("settings-appearance");
    expect(parseSettingsSectionHash("#settings-language", false)).toBe("settings-language");
  });

  test("visible indices stay gap-free for a normal account", () => {
    expect(selectSettingsSections(false).map((section) => section.index)).toEqual([
      "01",
      "02",
      "03",
      "04",
    ]);
  });
});
