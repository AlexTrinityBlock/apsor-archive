// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
import { createElement, isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  onlineManager,
  QueryClient,
  QueryClientProvider,
  QueryObserver,
} from "@tanstack/react-query";

import { ApiError } from "../../../apis/fetch-client";
import { getGetSummaryQueryKey } from "../../generated-apis-types/memories/memories";
import type {
  SummarySchema,
  SummarySearchResultSchema,
} from "../../generated-apis-types/schemas";
import { I18nProvider } from "../../i18n";
import { SummaryResultCard } from "./SearchResultCard";
import { SummaryLoadStatus } from "./SummaryLoadStatus";
import {
  hasRetryButton,
  isSummaryGone,
  shouldReturnFocus,
  summaryCardText,
  summaryLoadState,
  summaryQueryOptions,
  type SummaryLoadState,
} from "./summary-card";

const WINDOW = "the heron ledger window";
const WHOLE = `${WINDOW} and the rest of the compressed summary, read whole`;

const hit: SummarySearchResultSchema = {
  memory_summary_id: 7,
  update_time: "2026-05-04T09:00:00Z",
  chunk: 2,
  chunk_id: 70,
  content: WINDOW,
  summary_chars: WHOLE.length,
  period_start: "2026-05-01T09:00:00Z",
  period_end: "2026-05-04T09:00:00Z",
  themes: ["heron"],
  memory_count: 4,
  source_memory_ids: [1, 2, 3, 4],
  score: 0.5,
  matched_by: ["vector"],
};

const wholeSummary = {
  memory_summary_id: 7,
  content: WHOLE,
  period_start: hit.period_start,
  period_end: hit.period_end,
  memory_count: 4,
  source_memory_ids: [1, 2, 3, 4],
  themes: ["heron"],
  generator: "extractive",
} as SummarySchema;

const gone = new ApiError(404, "summary_not_found", "Summary not found.", null);
const offline = new ApiError(503, "http_error", "Service unavailable.", null);

/**
 * Renders inside the i18n provider with a fixed English browser locale. Bun's
 * navigator reports no language, so pin one for locale detection while
 * rendering and put the runtime's own back afterwards.
 */
function renderEnglish(node: ReactNode): string {
  const original = (globalThis as { navigator?: unknown }).navigator;
  const pin = (value: unknown) =>
    Object.defineProperty(globalThis, "navigator", {
      value,
      configurable: true,
      writable: true,
    });
  pin({ language: "en", languages: ["en"] });
  try {
    return renderToStaticMarkup(createElement(I18nProvider, null, node));
  } finally {
    pin(original);
  }
}

function renderStatus(state: SummaryLoadState): string {
  return renderEnglish(createElement(SummaryLoadStatus, { state, onRetry: () => undefined }));
}

/** Every element in a rendered tree, depth first. */
function elements(node: ReactNode): ReactElement<{ children?: ReactNode }>[] {
  if (Array.isArray(node)) {
    return node.flatMap((child: ReactNode) => elements(child));
  }
  if (!isValidElement<{ children?: ReactNode }>(node)) {
    return [];
  }
  return [node, ...elements(node.props.children)];
}

describe("summary card lazy expand", () => {
  test("the whole summary is fetched only while the card is expanded", () => {
    expect(summaryQueryOptions(false).query.enabled).toBe(false);
    expect(summaryQueryOptions(true).query.enabled).toBe(true);
  });

  test("a missing summary is never retried; other failures retry once", () => {
    const { retry } = summaryQueryOptions(true).query;
    expect(retry(0, gone)).toBe(false);
    expect(retry(0, offline)).toBe(true);
    expect(retry(1, offline)).toBe(false);
    expect(retry(0, new TypeError("Failed to fetch"))).toBe(true);
  });

  test("the card shows its window until the whole text is expanded and loaded", () => {
    expect(summaryCardText(WINDOW, undefined, false)).toEqual({ text: WINDOW, isWhole: false });
    expect(summaryCardText(WINDOW, WHOLE, false)).toEqual({ text: WINDOW, isWhole: false });
    // Expanded but still loading: the window stays on screen.
    expect(summaryCardText(WINDOW, undefined, true)).toEqual({ text: WINDOW, isWhole: false });
    expect(summaryCardText(WINDOW, WHOLE, true)).toEqual({ text: WHOLE, isWhole: true });
  });

  test("a collapsed card renders the window and the read-full control", () => {
    const queryClient = new QueryClient();
    // Even with the whole summary cached, a collapsed card shows only its window.
    queryClient.setQueryData(getGetSummaryQueryKey(7), wholeSummary);
    const markup = renderEnglish(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(SummaryResultCard, { result: hit, query: "heron", rank: 1 }),
      ),
    );
    expect(markup).toContain("Window #2");
    expect(markup).toContain('aria-expanded="false"');
    expect(markup).toContain("Read full summary");
    expect(markup).not.toContain("read whole");
    // The status region is mounted but silent while the card is collapsed.
    expect(markup).toContain('<div class="search-result__load" aria-live="polite"></div>');
  });
});

/** An observer over the whole summary, retried the way the card retries it. */
function summaryObserver(
  queryClient: QueryClient,
  id: number,
  queryFn: () => Promise<SummarySchema>,
) {
  return new QueryObserver(queryClient, {
    queryKey: getGetSummaryQueryKey(id),
    queryFn,
    retry: summaryQueryOptions(true).query.retry,
    retryDelay: 0,
  });
}

/** The observer's result as the card would read it right now. */
function current(queryClient: QueryClient, observer: ReturnType<typeof summaryObserver>) {
  return observer.getOptimisticResult(queryClient.defaultQueryOptions(observer.options));
}

describe("summary card load state", () => {
  const idle = { data: undefined, error: null };

  test("a collapsed card or a loaded summary says nothing", () => {
    expect(summaryLoadState(false, idle, false)).toBe("idle");
    expect(summaryLoadState(false, { ...idle, error: offline }, false)).toBe("idle");
    expect(summaryLoadState(true, { ...idle, data: wholeSummary }, false)).toBe("idle");
    // A refetch of a loaded summary does not flash the loader or the retry row.
    expect(summaryLoadState(true, { ...idle, data: wholeSummary }, true)).toBe("idle");
  });

  test("an expanded card loads until the first answer", () => {
    // Enabled, started or not: loading, never an empty success.
    expect(summaryLoadState(true, idle, false)).toBe("loading");
  });

  test("only summary_not_found means the summary is gone", () => {
    expect(isSummaryGone(gone)).toBe(true);
    expect(isSummaryGone(new ApiError(404, "file_not_found", "", null))).toBe(false);
    expect(isSummaryGone(new ApiError(403, "forbidden", "", null))).toBe(false);
    expect(isSummaryGone(new Error("network"))).toBe(false);
    expect(summaryLoadState(true, { ...idle, error: gone }, false)).toBe("gone");
    expect(summaryLoadState(true, { ...idle, error: offline }, false)).toBe("error");
    const network = { ...idle, error: new TypeError("Failed to fetch") };
    expect(summaryLoadState(true, network, false)).toBe("error");
  });

  test("a running Retry keeps the failure row, then settles to error or gone", () => {
    // React Query clears the error while a query without data refetches.
    expect(summaryLoadState(true, idle, true)).toBe("retrying");
    // The fetch settled before the flag was cleared: show its outcome.
    expect(summaryLoadState(true, { ...idle, error: offline }, true)).toBe("error");
    expect(summaryLoadState(true, { ...idle, error: gone }, true)).toBe("gone");
  });

  test("React Query results map to error, retrying, then the whole summary", async () => {
    const queryClient = new QueryClient();
    let fail = true;
    const observer = summaryObserver(queryClient, 7, () =>
      fail ? Promise.reject(offline) : Promise.resolve(wholeSummary),
    );
    const unsubscribe = observer.subscribe(() => undefined);
    try {
      await observer.refetch();
      expect(summaryLoadState(true, current(queryClient, observer), false)).toBe("error");

      fail = false;
      const retried = observer.refetch();
      // The result clears `error` while it refetches; only the flag says "retrying".
      expect(current(queryClient, observer).error).toBeNull();
      expect(summaryLoadState(true, current(queryClient, observer), false)).toBe("loading");
      expect(summaryLoadState(true, current(queryClient, observer), true)).toBe("retrying");
      await retried;
      expect(summaryLoadState(true, current(queryClient, observer), true)).toBe("idle");
      const data = current(queryClient, observer).data;
      expect(summaryCardText(WINDOW, data?.content, true)).toEqual({ text: WHOLE, isWhole: true });
    } finally {
      unsubscribe();
      queryClient.clear();
    }
  });

  test("an offline Retry pauses and still counts as retrying", async () => {
    const queryClient = new QueryClient();
    // A mounted client resumes paused fetches when the online manager says so.
    queryClient.mount();
    let fail = true;
    const observer = summaryObserver(queryClient, 9, () =>
      fail ? Promise.reject(offline) : Promise.resolve(wholeSummary),
    );
    const unsubscribe = observer.subscribe(() => undefined);
    try {
      await observer.refetch();
      fail = false;
      onlineManager.setOnline(false);
      const retried = observer.refetch();
      const paused = current(queryClient, observer);
      expect(paused.fetchStatus).toBe("paused");
      expect(paused.isFetching).toBe(false);
      expect(paused.error).toBeNull();
      expect(summaryLoadState(true, paused, true)).toBe("retrying");
      onlineManager.setOnline(true);
      await retried;
      expect(summaryLoadState(true, current(queryClient, observer), true)).toBe("idle");
    } finally {
      onlineManager.setOnline(true);
      unsubscribe();
      queryClient.unmount();
      queryClient.clear();
    }
  });

  test("a missing summary fails at once, without an automatic retry", async () => {
    const queryClient = new QueryClient();
    let calls = 0;
    const observer = summaryObserver(queryClient, 8, () => {
      calls += 1;
      return Promise.reject(gone);
    });
    const unsubscribe = observer.subscribe(() => undefined);
    try {
      await observer.refetch();
      expect(calls).toBe(1);
      expect(summaryLoadState(true, current(queryClient, observer), false)).toBe("gone");
    } finally {
      unsubscribe();
      queryClient.clear();
    }
  });
});

describe("summary card focus return", () => {
  test("focus returns to the expand button when the retry row leaves with it", () => {
    expect(hasRetryButton("error")).toBe(true);
    expect(hasRetryButton("retrying")).toBe(true);
    expect(hasRetryButton("gone")).toBe(false);
    expect(hasRetryButton("idle")).toBe(false);
    // The retry found the summary missing, or loaded it, and focus fell to the body.
    expect(shouldReturnFocus("retrying", "gone", true)).toBe(true);
    expect(shouldReturnFocus("retrying", "idle", true)).toBe(true);
    expect(shouldReturnFocus("error", "idle", true)).toBe(true);
  });

  test("focus stays where it is otherwise", () => {
    // The row is still on screen: the button kept focus.
    expect(shouldReturnFocus("retrying", "error", true)).toBe(false);
    expect(shouldReturnFocus("error", "retrying", true)).toBe(false);
    // The reader had moved focus elsewhere.
    expect(shouldReturnFocus("retrying", "idle", false)).toBe(false);
    // There was no retry row to lose focus from.
    expect(shouldReturnFocus("loading", "idle", true)).toBe(false);
    expect(shouldReturnFocus("loading", "gone", true)).toBe(false);
  });
});

describe("summary card load status", () => {
  test("loading shows a hidden spinner and visible text in the one polite live region", () => {
    const markup = renderStatus("loading");
    expect(markup).toContain('aria-live="polite"');
    expect(markup).toContain('<span class="search-result__load-spinner" aria-hidden="true">');
    expect(markup).toContain("<span>Loading the whole summary…</span>");
    // The spinner's own status role sits inside the aria-hidden wrapper, so
    // the outer region is the only one announced.
    expect(markup.split('aria-live="polite"')).toHaveLength(3);
    expect(markup.indexOf('role="status"')).toBeGreaterThan(markup.indexOf('aria-hidden="true"'));
    expect(markup).not.toContain("Retry");
    expect(renderStatus("idle")).toBe(
      '<div class="search-result__load" aria-live="polite"></div>',
    );
  });

  test("an error says only the snippet is shown and offers Retry", () => {
    const markup = renderStatus("error");
    expect(markup).toContain('aria-live="polite"');
    expect(markup).toContain("Could not load the whole summary");
    expect(markup).toContain("Showing only the matched snippet.");
    expect(markup).toContain('aria-disabled="false"');
    expect(markup).toContain(">Retry</button>");
  });

  test("a running retry keeps the failure row and a focusable, aria-disabled button", () => {
    const markup = renderStatus("retrying");
    expect(markup).toContain("Could not load the whole summary");
    expect(markup).toContain('aria-disabled="true"');
    expect(markup).toContain(">Retrying…</button>");
    expect(markup).not.toContain("disabled=\"\"");
  });

  test("a missing summary has its own message and no Retry", () => {
    const markup = renderStatus("gone");
    expect(markup).toContain("This summary no longer exists");
    expect(markup).toContain("Showing only the matched snippet.");
    expect(markup).not.toContain("Retry");
    expect(markup).not.toContain("<button");
  });

  /** Renders the status inside a probe and returns its Retry button's click handler. */
  function retryClick(state: SummaryLoadState, onRetry: () => void): () => void {
    let tree: ReactNode = null;
    // Render the status as part of a probe so its hooks run inside React,
    // then find the button in the returned tree.
    function Probe() {
      tree = SummaryLoadStatus({ state, onRetry });
      return tree;
    }
    renderEnglish(createElement(Probe));
    const buttons = elements(tree).filter(
      (element) => typeof (element.props as { onClick?: unknown }).onClick === "function",
    );
    expect(buttons).toHaveLength(1);
    return (buttons[0].props as { onClick: () => void }).onClick;
  }

  test("Retry calls the refetch it was given", () => {
    let retries = 0;
    retryClick("error", () => {
      retries += 1;
    })();
    expect(retries).toBe(1);
  });

  test("pressing the button again while a retry runs does nothing", () => {
    let retries = 0;
    retryClick("retrying", () => {
      retries += 1;
    })();
    expect(retries).toBe(0);
  });
});
