// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { getGetSummaryQueryKey } from "../../generated-apis-types/memories/memories";
import type {
  SummarySchema,
  SummarySearchResultSchema,
} from "../../generated-apis-types/schemas";
import { I18nProvider } from "../../i18n";
import { SummaryResultCard } from "./SearchResultCard";
import { summaryCardText, summaryQueryOptions } from "./summary-card";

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

describe("summary card lazy expand", () => {
  test("the whole summary is fetched only while the card is expanded", () => {
    expect(summaryQueryOptions(false)).toEqual({ query: { enabled: false } });
    expect(summaryQueryOptions(true)).toEqual({ query: { enabled: true } });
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
    const whole: SummarySchema = {
      memory_summary_id: 7,
      content: WHOLE,
      period_start: hit.period_start,
      period_end: hit.period_end,
      memory_count: 4,
      source_memory_ids: [1, 2, 3, 4],
      themes: ["heron"],
      generator: "extractive",
    } as SummarySchema;
    queryClient.setQueryData(getGetSummaryQueryKey(7), whole);
    // Bun's navigator reports no language, so pin one for locale detection
    // while rendering and put the runtime's own back afterwards.
    const original = (globalThis as { navigator?: unknown }).navigator;
    const pin = (value: unknown) =>
      Object.defineProperty(globalThis, "navigator", {
        value,
        configurable: true,
        writable: true,
      });
    pin({ language: "en", languages: ["en"] });
    let markup: string;
    try {
      markup = renderToStaticMarkup(
        createElement(
          I18nProvider,
          null,
          createElement(
            QueryClientProvider,
            { client: queryClient },
            createElement(SummaryResultCard, { result: hit, query: "heron", rank: 1 }),
          ),
        ),
      );
    } finally {
      pin(original);
    }
    expect(markup).toContain("Window #2");
    expect(markup).toContain('aria-expanded="false"');
    expect(markup).toContain("Read full summary");
    expect(markup).not.toContain("read whole");
  });
});
