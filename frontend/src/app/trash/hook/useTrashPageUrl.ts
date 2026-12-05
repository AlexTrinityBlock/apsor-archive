import { useEffect, useState } from "react";
import type { SetURLSearchParams } from "react-router-dom";

import { TRASH_SEARCH_DEBOUNCE_MS } from "../trash-rules";

const FOCUS_HIGHLIGHT_MS = 2_000;

function withoutParam(current: URLSearchParams, name: string): URLSearchParams {
  const updated = new URLSearchParams(current);
  updated.delete(name);
  return updated;
}

/**
 * The search box keeps a local draft and writes `?q=` after a short pause, so
 * typing never floods history; clearing the box returns to the chosen view.
 */
export function useSearchDraft(
  query: string,
  setParams: SetURLSearchParams,
): readonly [string, (value: string) => void] {
  const [draft, setDraft] = useState(query);
  useEffect(() => {
    const handle = window.setTimeout(() => {
      const next = draft.trim();
      if (next === query) {
        return;
      }
      setParams(
        (current) => {
          const updated = withoutParam(current, "focus");
          if (next) {
            updated.set("q", next);
          } else {
            updated.delete("q");
          }
          return updated;
        },
        { replace: true },
      );
    }, TRASH_SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(handle);
  }, [draft, query, setParams]);
  return [draft, setDraft] as const;
}

/**
 * `?focus=` scrolls one loaded entry into view; the row stays highlighted
 * while the parameter is present, which is removed again after two seconds.
 */
export function useFocusEntry(
  focus: number | null,
  loaded: boolean,
  setParams: SetURLSearchParams,
): void {
  useEffect(() => {
    if (focus === null || !loaded) {
      return;
    }
    document
      .getElementById(`trash-entry-${focus}`)
      ?.scrollIntoView({ block: "center", behavior: "smooth" });
    const handle = window.setTimeout(() => {
      setParams((current) => withoutParam(current, "focus"), { replace: true });
    }, FOCUS_HIGHLIGHT_MS);
    return () => window.clearTimeout(handle);
  }, [focus, loaded, setParams]);
}
