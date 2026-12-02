import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type Ref,
} from "react";
import { useQueries } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";

import type {
  TimelineEventSchema,
  TimelineResponseSchema,
} from "../generated-apis-types/schemas";

import { Button } from "../component/Button";
import { EmptyState } from "../component/EmptyState";
import {
  MemoryDeprecateDialog,
  MemoryEditDialog,
  type MemoryActionTarget,
} from "../component/memory/MemoryActionDialogs";
import { WriteMemoryDialog } from "../component/memory/WriteMemoryDialog";
import { useListMemories } from "../generated-apis-types/memories/memories";
import {
  getReadTimelineQueryOptions,
  useReadTimeline,
} from "../generated-apis-types/timeline/timeline";
import { useI18n, type Translate } from "../i18n";
import {
  WRITE_MEMORY_PARAM,
  WRITE_MEMORY_VALUE,
  clearWriteMemoryRequest,
  readMemorySubject,
  readWriteMemoryRequest,
} from "../../lib/library-url";

import { AgentMemoryList } from "./component/AgentMemoryList";
import { MemorySubjectSwitch } from "./component/MemorySubjectSwitch";

import { TimelineControls } from "./component/TimelineControls";
import { TimelineDensity } from "./component/TimelineDensity";
import { TimelineHeader } from "./component/TimelineHeader";
import {
  TimelineSentinel,
  TimelineSpine,
  buildWindowView,
  earlierWindowLabel,
  type SentinelState,
  type TimelineWindowView,
} from "./component/TimelineSpine";
import { TimelineErrorState, TimelineSkeleton } from "./component/TimelineStates";
import {
  addDays,
  formatDotRange,
  formatRangeCaption,
  isWithinApiRange,
  parseDateParams,
  readHistoryParam,
  readRangeParam,
  startOfDay,
  toDateInput,
  writeDateParams,
  writeHistoryParam,
  writeRangeParam,
} from "./component/helpers";
import { useTimelineAutoLoad } from "./hook/useTimelineAutoLoad";
import "./timeline.css";

interface EarlierState {
  readonly key: string;
  readonly anchors: readonly Date[];
}

interface UrlDefaultsInput {
  readonly searchParams: URLSearchParams;
  readonly setSearchParams: ReturnType<typeof useSearchParams>[1];
  readonly urlDate: Date | null;
  readonly memoriesPending: boolean;
  readonly newestDate: Date | null;
  readonly fallbackDay: Date;
  readonly range: number;
  readonly includeHistory: boolean;
}

function writeWindowParams(
  params: URLSearchParams,
  anchor: Date,
  range: number,
  includeHistory: boolean,
): void {
  writeDateParams(params, anchor);
  writeRangeParam(params, range);
  writeHistoryParam(params, includeHistory);
}

/** Writes the canonical date, `day_range`, and history keys once the anchor is known. */
function useTimelineUrlDefaults({
  searchParams,
  setSearchParams,
  urlDate,
  memoriesPending,
  newestDate,
  fallbackDay,
  range,
  includeHistory,
}: UrlDefaultsInput): void {
  const defaultsApplied = useRef(false);

  useEffect(() => {
    if (defaultsApplied.current) {
      return;
    }
    if (urlDate === null && memoriesPending) {
      return;
    }
    defaultsApplied.current = true;

    const next = new URLSearchParams(searchParams);
    let changed = false;
    if (urlDate === null) {
      writeDateParams(next, newestDate ?? fallbackDay);
      changed = true;
    }
    if (next.get("day_range") !== String(range) || next.has("range")) {
      writeRangeParam(next, range);
      changed = true;
    }
    if (
      (includeHistory && next.get("include_history") !== "true") ||
      (!includeHistory && next.has("include_history"))
    ) {
      writeHistoryParam(next, includeHistory);
      changed = true;
    }
    if (changed) {
      setSearchParams(next, { replace: true });
    }
  }, [
    fallbackDay,
    includeHistory,
    memoriesPending,
    newestDate,
    range,
    searchParams,
    setSearchParams,
    urlDate,
  ]);
}

interface SentinelInput {
  readonly isLoadingEarlier: boolean;
  readonly loadingEarlierLabel: string | null;
  readonly earlierError: unknown;
  readonly earlierErrorLabel: string;
  readonly canLoadEarlier: boolean;
  readonly lastWindowEmpty: boolean;
  readonly lastEarlierLabel: string | null;
  readonly nextEarlierLabel: string;
  readonly t: Translate;
}

function buildSentinelState({
  isLoadingEarlier,
  loadingEarlierLabel,
  earlierError,
  earlierErrorLabel,
  canLoadEarlier,
  lastWindowEmpty,
  lastEarlierLabel,
  nextEarlierLabel,
  t,
}: SentinelInput): SentinelState {
  if (isLoadingEarlier) {
    return { kind: "loading", nextLabel: loadingEarlierLabel ?? nextEarlierLabel };
  }
  if (earlierError) {
    return { kind: "error", nextLabel: earlierErrorLabel, error: earlierError };
  }
  if (!canLoadEarlier) {
    return {
      kind: "exhausted",
      title: t("insights.timeline.page.exhaustedEarliestTitle"),
      detail: t("insights.timeline.page.exhaustedEarliestDetail"),
    };
  }
  if (lastWindowEmpty) {
    return {
      kind: "exhausted",
      title: t("insights.timeline.page.exhaustedEmptyTitle", {
        label: lastEarlierLabel ?? nextEarlierLabel,
      }),
      detail: t("insights.timeline.spine.keepScrollingEarlier"),
    };
  }
  return { kind: "ready" };
}

function buildEmptyDescription(
  data: TimelineResponseSchema,
  caption: string,
  includeHistory: boolean,
  t: Translate,
  formatNumber: (value: number) => string,
): string {
  if (data.total > 0) {
    return t("insights.timeline.page.emptySampled", {
      count: formatNumber(data.total),
    });
  }
  let description = t("insights.timeline.page.emptyBase", { caption });
  if (!includeHistory) {
    description += t("insights.timeline.page.emptyHistoryNote");
  }
  return description;
}

interface BodyInput {
  readonly awaitingAnchor: boolean;
  readonly isPending: boolean;
  readonly isError: boolean;
  readonly error: unknown;
  readonly isFetching: boolean;
  readonly onRetry: () => void;
  readonly data: TimelineResponseSchema | undefined;
  readonly anchor: Date;
  readonly onAnchorChange: (date: Date) => void;
  readonly windows: readonly TimelineWindowView[];
  readonly currentEmptyContent: ReactNode;
  readonly isLoadingEarlier: boolean;
  readonly sentinelState: SentinelState;
  readonly sentinelRef: Ref<HTMLDivElement>;
  readonly onRetryEarlier: () => void;
  readonly onEditMemory: (event: TimelineEventSchema) => void;
  readonly onDeprecateMemory: (event: TimelineEventSchema) => void;
}

function renderTimelineBody({
  awaitingAnchor,
  isPending,
  isError,
  error,
  isFetching,
  onRetry,
  data,
  anchor,
  onAnchorChange,
  windows,
  currentEmptyContent,
  isLoadingEarlier,
  sentinelState,
  sentinelRef,
  onRetryEarlier,
  onEditMemory,
  onDeprecateMemory,
}: BodyInput): ReactNode {
  if (awaitingAnchor || (isPending && !data)) {
    return <TimelineSkeleton />;
  }
  if (isError) {
    return <TimelineErrorState error={error} onRetry={onRetry} isRetrying={isFetching} />;
  }
  if (!data) {
    return <TimelineSkeleton />;
  }
  return (
    <>
      <TimelineDensity data={data} anchor={anchor} onAnchorChange={onAnchorChange} />
      <TimelineSpine
        windows={windows}
        currentEmptyContent={currentEmptyContent}
        loadingEarlier={isLoadingEarlier}
        onEditMemory={onEditMemory}
        onDeprecateMemory={onDeprecateMemory}
        sentinel={
          <TimelineSentinel
            state={sentinelState}
            sentinelRef={sentinelRef}
            onRetry={onRetryEarlier}
          />
        }
      />
    </>
  );
}

/**
 * The memory home. `?subject=agent` switches from the person's chronology to
 * the agent's own memories and story memories; each view owns its own hooks.
 */
export function TimelinePage() {
  const [searchParams] = useSearchParams();
  return readMemorySubject(searchParams) === "agent" ? (
    <AgentMemoryList />
  ) : (
    <UserTimeline />
  );
}

/**
 * Complete chronology: a real date window, a hairline density strip, and a
 * continuous spine of every event. The URL owns the anchor, range, and history
 * switch. Scrolling to the sentinel requests the previous API window and appends
 * it; the agent tool keeps its sparse sample.
 */
function UserTimeline() {
  const { t, formatDate, formatNumber } = useI18n();
  const [searchParams, setSearchParams] = useSearchParams();
  const [editTarget, setEditTarget] = useState<MemoryActionTarget | null>(null);
  const [deprecateTarget, setDeprecateTarget] =
    useState<MemoryActionTarget | null>(null);
  const [sentinelElement, setSentinelElement] = useState<HTMLDivElement | null>(
    null,
  );
  const sentinelRef = useCallback((element: HTMLDivElement | null) => {
    setSentinelElement(element);
  }, []);
  const loadInFlightRef = useRef(false);
  const fallbackDay = useMemo(() => startOfDay(new Date()), []);
  const urlDate = useMemo(() => parseDateParams(searchParams), [searchParams]);

  const latestMemories = useListMemories({ limit: 1 });
  const newestMemory = latestMemories.data?.resources[0] ?? null;
  const newestTime = newestMemory?.update_time ?? null;
  const newestDate = useMemo(() => {
    if (!newestTime) {
      return null;
    }
    const parsed = new Date(newestTime);
    if (Number.isNaN(parsed.getTime())) {
      return null;
    }
    const day = startOfDay(parsed);
    return isWithinApiRange(day) ? day : null;
  }, [newestTime]);

  const anchor = useMemo(
    () => urlDate ?? newestDate ?? fallbackDay,
    [urlDate, newestDate, fallbackDay],
  );
  const range = readRangeParam(searchParams);
  const includeHistory = readHistoryParam(searchParams);
  const windowKey = `${toDateInput(anchor)}|${range}|${includeHistory ? "history" : "current"}`;
  const fallbackRangeStart = toDateInput(addDays(anchor, -(range - 1)));

  useTimelineUrlDefaults({
    searchParams,
    setSearchParams,
    urlDate,
    memoriesPending: latestMemories.isPending,
    newestDate,
    fallbackDay,
    range,
    includeHistory,
  });

  const updateParams = useCallback(
    (update: (params: URLSearchParams) => void) => {
      setSearchParams(
        (previous) => {
          const next = new URLSearchParams(previous);
          update(next);
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  // The Write memory dialog lives in the URL (`?write=memory[&supersedes=…]`)
  // so the retired new-memory page and other surfaces can deep-link into it.
  const writeRequest = readWriteMemoryRequest(searchParams);
  const openWriteMemory = useCallback(() => {
    updateParams((next) => {
      next.set(WRITE_MEMORY_PARAM, WRITE_MEMORY_VALUE);
    });
  }, [updateParams]);
  const closeWriteMemory = useCallback(() => {
    setSearchParams((previous) => clearWriteMemoryRequest(previous), {
      replace: true,
    });
  }, [setSearchParams]);

  const handleAnchorChange = (date: Date) => {
    updateParams((next) => writeWindowParams(next, date, range, includeHistory));
  };

  const handleShift = (days: number) => {
    const target = addDays(anchor, days);
    if (!isWithinApiRange(target)) {
      return;
    }
    updateParams((next) => writeWindowParams(next, target, range, includeHistory));
  };

  const memoryTarget = (
    event: TimelineEventSchema,
  ): MemoryActionTarget | null => {
    if (event.kind !== "memory" || typeof event.memory_id !== "number") {
      return null;
    }
    return {
      memory_id: event.memory_id,
      title: event.title ?? "",
      content: event.content,
      status: event.status ?? undefined,
    };
  };

  const openEditMemory = (event: TimelineEventSchema) => {
    const target = memoryTarget(event);
    if (target) {
      setEditTarget(target);
    }
  };

  const openDeprecateMemory = (event: TimelineEventSchema) => {
    const target = memoryTarget(event);
    if (target) {
      setDeprecateTarget(target);
    }
  };

  const handleRangeChange = (nextRange: number) => {
    updateParams((next) => writeWindowParams(next, anchor, nextRange, includeHistory));
  };

  const handleHistoryChange = (enabled: boolean) => {
    updateParams((next) => writeWindowParams(next, anchor, range, enabled));
  };

  const handleJumpToday = () => {
    updateParams((next) =>
      writeWindowParams(next, startOfDay(new Date()), range, includeHistory),
    );
  };

  const awaitingAnchor = urlDate === null && latestMemories.isPending;
  const timeline = useReadTimeline(
    {
      year: anchor.getFullYear(),
      month: anchor.getMonth() + 1,
      day: anchor.getDate(),
      day_range: range,
      include_history: includeHistory,
      complete: true,
    },
    { query: { enabled: !awaitingAnchor } },
  );
  const data = timeline.data;

  const caption = data
    ? formatRangeCaption(data.range_start, data.range_end, formatDate)
    : formatRangeCaption(fallbackRangeStart, toDateInput(anchor), formatDate);
  const rangeLabel = data
    ? formatDotRange(data.range_start, data.range_end)
    : formatDotRange(fallbackRangeStart, toDateInput(anchor));

  const [earlierState, setEarlierState] = useState<EarlierState>({
    key: windowKey,
    anchors: [],
  });
  const earlierAnchors = earlierState.key === windowKey ? earlierState.anchors : [];
  const nextEarlierAnchor = addDays(anchor, -range * (earlierAnchors.length + 1));
  const canLoadEarlier = isWithinApiRange(nextEarlierAnchor);
  const nextEarlierLabel = earlierWindowLabel(
    anchor,
    range,
    earlierAnchors.length,
    formatDate,
  );

  const earlierQueryOptions = earlierAnchors.map((date) =>
    getReadTimelineQueryOptions({
      year: date.getFullYear(),
      month: date.getMonth() + 1,
      day: date.getDate(),
      day_range: range,
      include_history: includeHistory,
      complete: true,
    }),
  );
  const earlierQueries = useQueries({ queries: earlierQueryOptions });

  const isLoadingEarlier = earlierQueries.some(
    (query) => query.isPending || query.isFetching,
  );
  const loadingEarlierIndex = earlierQueries.findIndex(
    (query) => query.isPending || query.isFetching,
  );
  const loadingEarlierLabel =
    loadingEarlierIndex >= 0
      ? earlierWindowLabel(anchor, range, loadingEarlierIndex, formatDate)
      : null;
  const earlierErrorIndex = earlierQueries.findIndex((query) => query.isError);
  const earlierError = earlierErrorIndex >= 0 ? earlierQueries[earlierErrorIndex].error : null;
  const earlierErrorLabel =
    earlierErrorIndex >= 0
      ? earlierWindowLabel(anchor, range, earlierErrorIndex, formatDate)
      : nextEarlierLabel;
  const latestEarlierQuery =
    earlierQueries.length > 0 ? earlierQueries[earlierQueries.length - 1] : null;
  const lastWindowEmpty = Boolean(
    latestEarlierQuery?.data && latestEarlierQuery.data.total === 0,
  );
  const lastEarlierLabel =
    earlierAnchors.length > 0
      ? earlierWindowLabel(anchor, range, earlierAnchors.length - 1, formatDate)
      : null;

  // The auto-load hook keeps this callback in a ref, so it intentionally does
  // not need a stable identity. A normal function also keeps the React Compiler
  // from rejecting the Date-based closure as manual memoization.
  const handleLoadEarlier = () => {
    if (loadInFlightRef.current) {
      return;
    }
    loadInFlightRef.current = true;
    setEarlierState((previous) => {
      const anchors = previous.key === windowKey ? previous.anchors : [];
      const nextAnchor = addDays(anchor, -range * (anchors.length + 1));
      if (!isWithinApiRange(nextAnchor)) {
        return { key: windowKey, anchors };
      }
      return { key: windowKey, anchors: [...anchors, nextAnchor] };
    });
  };

  useEffect(() => {
    loadInFlightRef.current = false;
  }, [earlierState]);

  useTimelineAutoLoad({
    sentinel: sentinelElement,
    enabled: canLoadEarlier && !isLoadingEarlier && earlierError === null,
    resetKey: windowKey,
    onLoad: handleLoadEarlier,
  });

  const handleRetryEarlier = () => {
    const query = earlierErrorIndex >= 0 ? earlierQueries[earlierErrorIndex] : null;
    if (query) {
      void query.refetch();
    }
  };

  const sentinelState = buildSentinelState({
    isLoadingEarlier,
    loadingEarlierLabel,
    earlierError,
    earlierErrorLabel,
    canLoadEarlier,
    lastWindowEmpty,
    lastEarlierLabel,
    nextEarlierLabel,
    t,
  });

  const earlierWindows: TimelineWindowView[] = earlierAnchors.flatMap((date, index) => {
    const queryData = earlierQueries[index]?.data;
    if (!queryData) {
      return [];
    }
    return [
      buildWindowView(
        {
          key: `earlier-${toDateInput(date)}`,
          data: queryData,
          isCurrent: false,
        },
        t,
        formatDate,
      ),
    ];
  });

  const currentWindow =
    data && data.events.length > 0
      ? buildWindowView(
          { key: `current-${windowKey}`, data, isCurrent: true },
          t,
          formatDate,
        )
      : null;
  const windows = currentWindow ? [currentWindow, ...earlierWindows] : earlierWindows;

  const currentEmptyContent =
    data && data.events.length === 0 ? (
      <EmptyState
        icon="timeline"
        eyebrow={t("insights.timeline.page.emptyEyebrow")}
        title={t("insights.timeline.page.emptyTitle")}
        description={buildEmptyDescription(
          data,
          caption,
          includeHistory,
          t,
          formatNumber,
        )}
        className="timeline-empty-state"
        action={
          <div className="timeline-empty-actions">
            <Button variant="secondary" size="sm" onClick={handleJumpToday}>
              {t("insights.timeline.page.jumpToday")}
            </Button>
          </div>
        }
      />
    ) : undefined;

  return (
    <div className="content-container timeline-page">
      <MemorySubjectSwitch active="user" />
      <TimelineHeader
        rangeLabel={rangeLabel}
        isFetching={timeline.isFetching || awaitingAnchor}
        onWriteMemory={openWriteMemory}
      />
      <TimelineControls
        anchor={anchor}
        range={range}
        includeHistory={includeHistory}
        canGoEarlier={isWithinApiRange(addDays(anchor, -range))}
        canGoLater={isWithinApiRange(addDays(anchor, range))}
        onAnchorChange={handleAnchorChange}
        onShift={handleShift}
        onRangeChange={handleRangeChange}
        onHistoryChange={handleHistoryChange}
      />
      <div className="timeline-body">
        {renderTimelineBody({
          awaitingAnchor,
          isPending: timeline.isPending,
          isError: timeline.isError,
          error: timeline.error,
          isFetching: timeline.isFetching,
          onRetry: () => {
            void timeline.refetch();
          },
          data,
          anchor,
          onAnchorChange: handleAnchorChange,
          windows,
          currentEmptyContent,
          isLoadingEarlier,
          sentinelState,
          sentinelRef,
          onRetryEarlier: handleRetryEarlier,
          onEditMemory: openEditMemory,
          onDeprecateMemory: openDeprecateMemory,
        })}
      </div>

      {writeRequest ? (
        <WriteMemoryDialog
          initialSupersedes={writeRequest.supersedes}
          afterSave="stay"
          onClose={closeWriteMemory}
        />
      ) : null}
      {editTarget ? (
        <MemoryEditDialog
          memory={editTarget}
          onClose={() => setEditTarget(null)}
        />
      ) : null}
      {deprecateTarget ? (
        <MemoryDeprecateDialog
          memory={deprecateTarget}
          onClose={() => setDeprecateTarget(null)}
        />
      ) : null}
    </div>
  );
}
