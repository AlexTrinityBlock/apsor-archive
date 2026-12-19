import { useCallback, useEffect, useRef, useState } from "react";
import type { SetURLSearchParams } from "react-router-dom";

import { TRASH_SEARCH_DEBOUNCE_MS } from "../trash-rules";

const FOCUS_HIGHLIGHT_MS = 3_000;

function withoutParam(current: URLSearchParams, name: string): URLSearchParams {
  const updated = new URLSearchParams(current);
  updated.delete(name);
  return updated;
}

interface SearchDraft {
  readonly draft: string;
  /** The `?q=` value the draft last matched. */
  readonly source: string;
  /** The person typed since then; only then is the URL written. */
  readonly typed: boolean;
}

/**
 * The search box keeps a local draft and writes `?q=` after a short pause, so
 * typing never floods history; clearing the box returns to the chosen view.
 * The URL wins: when `?q=` changes from elsewhere (Show where it was, Back,
 * Forward, after emptying) the box follows it and nothing is written back.
 */
export function useSearchDraft(
  query: string,
  setParams: SetURLSearchParams,
): readonly [string, (value: string) => void] {
  const [state, setState] = useState<SearchDraft>({ draft: query, source: query, typed: false });
  if (state.source !== query) {
    // Our own write keeps the box as typed (a trailing space survives);
    // anything else replaces it with the URL's query.
    setState(
      query === state.draft.trim()
        ? { draft: state.draft, source: query, typed: false }
        : { draft: query, source: query, typed: false },
    );
  }
  const setDraft = useCallback((value: string) => {
    setState((current) => ({ ...current, draft: value, typed: true }));
  }, []);
  const { draft, typed } = state;
  useEffect(() => {
    if (!typed) {
      return;
    }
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
  }, [draft, query, setParams, typed]);
  return [draft, setDraft] as const;
}

/**
 * `?focus=` scrolls one loaded entry into view and hands it to `onFound`
 * (the page selects and focuses it); the row stays highlighted while the
 * parameter is present, which is removed again after two seconds.
 */
export function useFocusEntry(
  focus: number | null,
  loaded: boolean,
  setParams: SetURLSearchParams,
  onFound: (id: number) => void,
): void {
  const found = useRef(onFound);
  useEffect(() => {
    found.current = onFound;
  }, [onFound]);
  useEffect(() => {
    if (focus === null || !loaded) {
      return;
    }
    const row = document.getElementById(`trash-entry-${focus}`);
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    row?.scrollIntoView({ block: "center", behavior: reduced ? "auto" : "smooth" });
    found.current(focus);
    const handle = window.setTimeout(() => {
      setParams((current) => withoutParam(current, "focus"), { replace: true });
    }, FOCUS_HIGHLIGHT_MS);
    return () => window.clearTimeout(handle);
  }, [focus, loaded, setParams]);
}
