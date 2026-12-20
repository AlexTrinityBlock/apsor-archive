/**
 * What a tool call still being written shows in the live turn.
 *
 * A `run_code` call shows its program as it is written, read leniently from
 * the partial JSON arguments; every other tool shows only its step label,
 * never raw JSON.
 */
import { partialJsonStringField } from "../../lib/partial-json";
import type { ChatStreamToolDraft } from "./hook/stream-reducer";

export type ToolDraftView =
  | { readonly kind: "code"; readonly code: string }
  | { readonly kind: "label"; readonly name: string | null };

/**
 * The preview of one draft. A call the provider has not named yet is read as
 * a program once a `code` field appears, since `run_code` is the one tool a
 * model is offered.
 */
export function readToolDraft(draft: ChatStreamToolDraft): ToolDraftView {
  if (draft.name !== null && draft.name !== "run_code") {
    return { kind: "label", name: draft.name };
  }
  const code = partialJsonStringField(draft.argumentsText, "code");
  if (draft.name === "run_code") {
    return { kind: "code", code: code ?? "" };
  }
  return code === null ? { kind: "label", name: null } : { kind: "code", code };
}

/**
 * Characters of tool-call arguments still being written across the live
 * turn. The transcript's follow version includes it, so a growing program
 * keeps the reader at the bottom exactly like growing prose does.
 */
export function draftArgumentsLength(
  segments: readonly { readonly toolDrafts?: readonly ChatStreamToolDraft[] }[],
): number {
  let total = 0;
  for (const segment of segments) {
    for (const draft of segment.toolDrafts ?? []) {
      total += draft.argumentsText.length;
    }
  }
  return total;
}
