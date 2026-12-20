import { useCallback } from "react";

import { useToast } from "../../component/Toast";
import { useUpdateAgentSchedule } from "../../generated-apis-types/agent/agent";
import type { AgentScheduleSchema } from "../../generated-apis-types/schemas";
import { translateApiError } from "../../i18n";
import { formatRunTime } from "../schedule-text";
import { useScheduleCopy } from "./useScheduleCopy";
import { useStoreSchedule } from "./useStoreSchedule";

/**
 * Turn one schedule on or off at once, with a toast that says what happens
 * next. Trivially reversible, so it never asks first. On failure the switch
 * keeps the server's state and the toast says why.
 */
export function useScheduleToggle() {
  const { t, locale } = useScheduleCopy();
  const toast = useToast();
  const store = useStoreSchedule();
  const update = useUpdateAgentSchedule();

  const toggle = useCallback(
    async (schedule: AgentScheduleSchema, enabled: boolean) => {
      try {
        const updated = await update.mutateAsync({ scheduleId: schedule.id, data: { enabled } });
        await store(updated);
        if (!updated.enabled) {
          toast.info(t("schedules.row.pausedToast", { name: updated.name }));
        } else {
          toast.success(
            t("schedules.row.resumedToast", {
              name: updated.name,
              time: updated.next_run_at ? formatRunTime(updated.next_run_at, locale) : "—",
            }),
          );
        }
      } catch (error) {
        toast.error(translateApiError(error, t));
      }
    },
    [locale, store, t, toast, update],
  );

  return { toggle, pending: update.isPending };
}
