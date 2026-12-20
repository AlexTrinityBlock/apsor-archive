import { useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import {
  getGetAgentScheduleQueryKey,
  getListAgentSchedulesQueryKey,
} from "../../generated-apis-types/agent/agent";
import type { AgentScheduleDetailSchema } from "../../generated-apis-types/schemas";

/** Keep a saved schedule's detail and refresh the list, the only two keys a change touches. */
export function useStoreSchedule() {
  const queryClient = useQueryClient();
  return useCallback(
    async (schedule: AgentScheduleDetailSchema) => {
      queryClient.setQueryData(getGetAgentScheduleQueryKey(schedule.id), schedule);
      await queryClient.invalidateQueries({ queryKey: getListAgentSchedulesQueryKey() });
    },
    [queryClient],
  );
}
