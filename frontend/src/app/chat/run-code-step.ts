import type { ToolResultMeta } from "./types";

/** What a `run_code` card shows, read from its result data. */
export interface RunCodeStep {
  readonly code: string;
  readonly output: string;
  readonly outputTruncated: boolean;
  /** The final value, as JSON text; null when the program returned none. */
  readonly result: string | null;
  readonly error: string | null;
  readonly toolCalls: number | null;
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

export function readRunCodeStep(meta: ToolResultMeta): RunCodeStep {
  const data = meta.data ?? {};
  const fromArguments = meta.arguments?.code;
  const code = text(data.code) || text(fromArguments);
  const toolCalls =
    typeof data.tool_calls === "number" && Number.isFinite(data.tool_calls)
      ? data.tool_calls
      : null;
  return {
    code,
    output: text(data.output),
    outputTruncated: data.output_truncated === true,
    result: typeof data.result === "string" ? data.result : null,
    error: typeof data.error === "string" && data.error ? data.error : null,
    toolCalls,
  };
}
