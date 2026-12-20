import { useMemo } from "react";

import { useI18n } from "../../i18n";
import { browserTimeZone } from "../schedule-rules";
import type { ScheduleCopy } from "../schedule-text";

/** The translator, locale, and browser time zone the schedule copy needs. */
export function useScheduleCopy(): ScheduleCopy & { readonly browserZone: string } {
  const { t, tp, locale } = useI18n();
  const browserZone = useMemo(() => browserTimeZone(), []);
  return useMemo(() => ({ t, tp, locale, browserZone }), [t, tp, locale, browserZone]);
}
