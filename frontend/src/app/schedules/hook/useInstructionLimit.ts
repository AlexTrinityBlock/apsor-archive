import { useGetAgentScheduleLimits } from "../../generated-apis-types/agent/agent";
import { DEFAULT_INSTRUCTION_MAX_CHARS } from "../schedule-rules";

/**
 * The longest instruction a schedule may be saved with now (root's setting).
 * The server default stands in until it loads; the server enforces it either way.
 */
export function useInstructionLimit(): number {
  const query = useGetAgentScheduleLimits({ query: { staleTime: 60_000 } });
  return query.data?.instruction_max_chars ?? DEFAULT_INSTRUCTION_MAX_CHARS;
}
