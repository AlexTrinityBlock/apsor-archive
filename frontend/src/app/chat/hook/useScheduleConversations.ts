import { useMemo } from "react";

import { useListAgentSchedules } from "../../generated-apis-types/agent/agent";
import type { AgentScheduleSchema } from "../../generated-apis-types/schemas";
import { schedulesByConversation } from "../schedule";

/**
 * The account's schedules by the conversation each writes into. A
 * conversation does not name its schedule, so the rail icon and the header
 * line read the Schedules list (one shared, cached query).
 */
export function useScheduleConversations(): ReadonlyMap<number, AgentScheduleSchema> {
  const query = useListAgentSchedules({ query: { retry: false } });
  return useMemo(() => schedulesByConversation(query.data?.resources), [query.data]);
}
