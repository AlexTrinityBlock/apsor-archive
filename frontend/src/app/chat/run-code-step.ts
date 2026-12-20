import type { Translate, TranslatePlural } from "../i18n";
import { isToolFailure } from "./component/status";
import type { ToolResultMeta } from "./types";

/** What a `run_code` card shows, read from its result data. */
export interface RunCodeStep {
  readonly code: string;
  readonly output: string;
  readonly outputTruncated: boolean;
  /** The final value, as JSON text; null when the program returned none. */
  readonly result: string | null;
  readonly error: string | null;
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

export function readRunCodeStep(meta: ToolResultMeta): RunCodeStep {
  const data = meta.data ?? {};
  const fromArguments = meta.arguments?.code;
  const code = text(data.code) || text(fromArguments);
  return {
    code,
    output: text(data.output),
    outputTruncated: data.output_truncated === true,
    result: typeof data.result === "string" ? data.result : null,
    error: typeof data.error === "string" && data.error ? data.error : null,
  };
}

/**
 * The host functions a program uses to find and read tool definitions. Their
 * steps are bookkeeping, not work: the card names what they looked up, and
 * they never render as rows of their own.
 */
const LOOKUP_TOOLS: ReadonlySet<string> = new Set(["search_tools", "get_tools"]);

/** Whether a program step only looked tools up (`search_tools`, `get_tools`). */
export function isProgramLookup(tool: string | null): boolean {
  return tool !== null && LOOKUP_TOOLS.has(tool);
}

/** The real tool calls among a program's steps, in the order they ran. */
export function programToolCalls<T extends { readonly tool: string | null }>(
  steps: readonly T[],
): T[] {
  return steps.filter((step) => !isProgramLookup(step.tool));
}

/** The tool ids a program read with `get_tools`, once each, in order. */
export function lookedUpTools(steps: readonly ToolResultMeta[]): string[] {
  const ids: string[] = [];
  for (const step of steps) {
    if (step.tool !== "get_tools") {
      continue;
    }
    const tools = step.data?.tools;
    if (!Array.isArray(tools)) {
      continue;
    }
    for (const item of tools) {
      const id =
        typeof item === "object" && item !== null
          ? (item as Readonly<Record<string, unknown>>).id
          : null;
      if (typeof id === "string" && id.length > 0 && !ids.includes(id)) {
        ids.push(id);
      }
    }
  }
  return ids;
}

/** The status of a program's call that waits for the person's approval. */
export const AWAITING_APPROVAL = "awaiting approval";

/**
 * The `run_code` call a program's call belongs to: nested call ids are the
 * program's own id plus `#n`. Null for a call made directly by the model.
 */
export function programCallId(callId: string): string | null {
  const mark = callId.lastIndexOf("#");
  return mark > 0 ? callId.slice(0, mark) : null;
}

export type RunCodePhase = "running" | "waiting" | "failed" | "done";

/**
 * Where a `run_code` step stands, from its recorded status and its program's
 * steps: a program paused on a call that needs approval is waiting.
 */
export function runCodePhase(
  status: string | null,
  programSteps: readonly { readonly status: string | null }[] = [],
): RunCodePhase {
  const value = status?.toLowerCase() ?? "";
  if (
    value === AWAITING_APPROVAL ||
    programSteps.some((step) => step.status === AWAITING_APPROVAL)
  ) {
    return "waiting";
  }
  if (value === "running" || value === "pending" || value === "awaiting result") {
    return "running";
  }
  return isToolFailure(status) ? "failed" : "done";
}

/** The summary row's title key for each phase. */
export const RUN_CODE_TITLE_KEYS = {
  running: "chat.runCode.running",
  waiting: "chat.runCode.waiting",
  failed: "chat.runCode.failed",
  done: "chat.runCode.ran",
} as const satisfies Record<RunCodePhase, string>;

/**
 * The one-line summary: what the program did, plus how many real tools it
 * called when it called any ("Tool call script · 2 tool calls").
 */
export function runCodeSummary(
  phase: RunCodePhase,
  toolCalls: number,
  t: Translate,
  tp: TranslatePlural,
): string {
  const title = t(RUN_CODE_TITLE_KEYS[phase]);
  return toolCalls > 0 ? `${title} ${tp("chat.runCode.calls", toolCalls)}` : title;
}

/** Lines in a block of text, ignoring one trailing newline. */
export function lineCount(value: string): number {
  if (value.length === 0) {
    return 0;
  }
  return value.replace(/\n$/, "").split("\n").length;
}

/** The lines a long block shows before "Show all". */
export const RUN_CODE_PREVIEW_LINES = 20;
/** The characters a long block shows before "Show all"; one line can be huge. */
export const RUN_CODE_PREVIEW_CHARS = 2_000;

export interface ClippedText {
  readonly text: string;
  readonly clipped: boolean;
}

/**
 * The start of a long block: at most `maxLines` lines and `maxChars`
 * characters, whichever ends first. The full text stays one click away.
 */
export function clipLines(
  value: string,
  maxLines = RUN_CODE_PREVIEW_LINES,
  maxChars = RUN_CODE_PREVIEW_CHARS,
): ClippedText {
  let end = value.length;
  let seen = 0;
  for (let index = 0; index < value.length; index += 1) {
    if (value[index] === "\n") {
      seen += 1;
      if (seen === maxLines) {
        end = index;
        break;
      }
    }
  }
  end = Math.min(end, maxChars);
  const rest = value.slice(end);
  if (rest.trim().length === 0) {
    return { text: value, clipped: false };
  }
  return { text: value.slice(0, end).trimEnd(), clipped: true };
}
