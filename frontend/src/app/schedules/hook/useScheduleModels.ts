import { useMemo } from "react";

import { useGetMyModelAssignment } from "../../generated-apis-types/model-assignments/model-assignments";
import type { TranslationKey } from "../../i18n";
import {
  modelFieldVisible,
  scheduleModelLabel,
  scheduleModelOptions,
  scheduleSlot,
  type ScheduleModelOption,
} from "../schedule-model";

export interface ScheduleModels {
  readonly ready: boolean;
  readonly options: readonly ScheduleModelOption[];
  readonly slotId: number | null;
  readonly slotLabel: string | null;
  /** Whether a choice is worth offering for this stored value. */
  readonly visible: (value: number | null) => boolean;
}

/** The account's selectable endpoints and its schedule slot (the Default). */
export function useScheduleModels(): ScheduleModels {
  const query = useGetMyModelAssignment({ query: { staleTime: 60_000 } });
  const assignment = query.data;
  return useMemo(() => {
    const options = scheduleModelOptions(assignment);
    const slot = scheduleSlot(assignment);
    return {
      ready: assignment !== undefined,
      options,
      slotId: slot.id,
      slotLabel: slot.label,
      visible: (value: number | null) =>
        assignment !== undefined && modelFieldVisible(options, value, slot.id),
    };
  }, [assignment]);
}

/** The translated text of a stored choice, for a key family with Default and unavailable forms. */
export function scheduleModelText(
  models: ScheduleModels,
  value: number | null,
  t: (key: TranslationKey, vars?: Record<string, string>) => string,
  keys: {
    readonly default: TranslationKey;
    readonly unavailable: TranslationKey;
    readonly plainDefault: TranslationKey;
  },
): string {
  const text = scheduleModelLabel(models.options, value, models.slotLabel);
  if (text.kind === "default") {
    return text.label ? t(keys.default, { label: text.label }) : t(keys.plainDefault);
  }
  if (text.kind === "unavailable") {
    return t(keys.unavailable, { label: text.label });
  }
  return text.label;
}
