import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  useBlocker,
  useLocation,
  useNavigate,
  useParams,
  type BlockerFunction,
} from "react-router-dom";

import { ApiError } from "../../apis/fetch-client";
import { libraryFolderUrl } from "../../lib/library-url";
import {
  getIngestJob,
  getChatUploadFolder,
  getGetChatUploadFolderQueryKey,
} from "../generated-apis-types/files/files";
import { Button, ButtonLink } from "../component/Button";
import { Icon } from "../component/Icon";
import { Loader } from "../component/Loader";
import { useToast } from "../component/Toast";
import { useScrollLock } from "../hook/useScrollLock";
import {
  listAgentEntries,
  markAgentConversationSeen,
  useCreateAgentConversation,
  useForkAgentConversation,
  useGetAgentConversation,
  useListAgentApprovals,
  useListAgentConversations,
  useListAgentWebSources,
  useUpdateAgentConversation,
} from "../generated-apis-types/agent/agent";
import type {
  AgentApprovalSchema,
  AgentEntrySchema,
} from "../generated-apis-types/schemas";
import type { ScheduleGrant } from "../schedules/schedule-rules";
import {
  getActiveLocale,
  translate,
  translateApiErrorWithActiveLocale,
  useI18n,
  type TranslationKey,
} from "../i18n";
import {
  buildPersistedWorkTrace,
  mergeWorkTrace,
  type ResourceTarget,
} from "../agent/trace";
import { useMediaQuery } from "../agent/hook/useMediaQuery";
import { watchIngestJob } from "../library/component/library-utils";
import {
  MAX_CHAT_FILES_PER_MESSAGE,
  attachmentsAllReady,
  chatFileView,
  ingestPercent,
  isChatImageFile,
  isChatUploadFile,
  isUploadAbortError,
  nameClipboardImage,
  uploadChatFile,
  type ComposerAttachment,
} from "./attachments";
import { ApprovalStack } from "./component/ApprovalCard";
import {
  ChatComposer,
  type ChatComposerHandle,
} from "./component/ChatComposer";
import {
  CHAT_PANE_IDS,
  ChatHeader,
  INSPECTOR_TOGGLE_ID,
  type ChatPane,
} from "./component/ChatHeader";
import { ChatInspector, type InspectorTab } from "./component/ChatInspector";
import { ChatIntro } from "./component/ChatIntro";
import { ChatThread } from "./component/ChatThread";
import { ContextActions } from "./component/ContextActions";
import { ConversationRail } from "./component/ConversationRail";
import { JumpToLatest } from "./component/JumpToLatest";
import { LeaveRunDialog } from "./component/LeaveRunDialog";
import { ResourcePreviewDialog } from "./component/ResourcePreviewDialog";
import { ChatCompanion } from "../companion/component/ChatCompanion";
import { RetryBar } from "./component/RetryBar";
import { StreamingTurn } from "./component/StreamingTurn";
import { StreamErrorBanner, StreamLiveRegion } from "./component/StreamStatus";
import { SPLIT_BASIS_VAR, useChatSplit } from "./hook/useChatSplit";
import {
  useChatStream,
  type ChatStreamView,
  type StreamOutcome,
} from "./hook/useChatStream";
import { createStreamView } from "./hook/stream-reducer";
import { useConversationView } from "./hook/useConversationView";
import { useStickToBottom } from "./hook/useStickToBottom";
import { useScheduleConversations } from "./hook/useScheduleConversations";
import { useModelChoice } from "./hook/useModelChoice";
import { ModelPicker } from "./component/ModelPicker";
import { createEndpointField } from "./model-choice";
import { expiredApprovalKey } from "./schedule";
import {
  readDraft,
  writeDraft,
  type DraftKey,
  type DraftMap,
} from "./draft-map";
import { anchoredScrollTop } from "./scroll-follow";
import { draftArgumentsLength } from "./tool-draft";
import { buildMemoryTitles } from "./memory-titles";
import { splitLiveApprovals } from "./live-approvals";
import { shouldAttach } from "./attach-machine";
import {
  invalidateConversation,
  invalidateConversationList,
  seedNewConversation,
} from "./query";
import { CONVERSATION_LIST_POLL_MS } from "./live-sync";
import { useConversationLiveSync } from "./hook/useConversationLiveSync";
import { useMissingConversation } from "./hook/useMissingConversation";
import { readCarriedDraft } from "./missing-conversation";
import {
  clearLastChatConversation,
  rememberLastChatConversation,
} from "./session-storage";
import { readStoredRailOpen, storeRailOpen } from "./rail-preference";
import { hasUnsettledCompaction, type CompactionRunStatuses } from "./timeline";
import {
  buildSharedFileLinks,
  carriedFromEntryId,
  compactionRunId,
  isRecord,
  mergeEntries,
  numberValue,
  readRetryState,
  stringValue,
  type RetryState,
  transcriptText,
  type ChatFileView,
  type CitationToken,
  type ResourceMeta,
} from "./types";
import { ChatArchivedContext } from "./archived-context";
import { titleFromMessage } from "./format";
import {
  mergeWebSources,
  webSourcesFromEntries,
  WebSourcesContext,
} from "./web-sources";
import "./chat.css";
import "../agent/agent.css";

const PAGE_SIZE = 200;
const NO_ENTRIES: readonly AgentEntrySchema[] = [];
const NO_LIVE_TOOLS: readonly { readonly name: string; readonly data: unknown }[] = [];
const NARROW_QUERY = "(max-width: 899px)";
const ENTRY_HASH = /^#entry-(\d+)$/;
const ENTRY_HIGHLIGHT_MS = 2_000;
// While a stored compaction turn is still running (the page was reloaded or
// the connection dropped mid-turn), the transcript is refetched this often.
const RUNNING_COMPACTION_POLL_MS = 4_000;
const NO_RUN_STATUSES: CompactionRunStatuses = {};

/** The DOM id of an entry: a hidden carried copy points at its original. */
function entryAnchorId(entry: AgentEntrySchema): number {
  return carriedFromEntryId(entry) ?? entry.id;
}

function parseConversationId(value: string | undefined): number | null {
  if (!value || !/^\d+$/.test(value)) {
    return null;
  }
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    return translateApiErrorWithActiveLocale(error, "chat.page.errorFallback");
  }
  if (error instanceof Error && error.message.length > 0) {
    return error.message;
  }
  return translate(getActiveLocale(), "chat.page.errorFallback");
}

interface RouteDraft {
  readonly content: string;
  readonly attachments: readonly ChatFileView[];
}

function readRouteAttachments(value: unknown): ChatFileView[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const files: ChatFileView[] = [];
  for (const item of value) {
    if (!isRecord(item)) {
      continue;
    }
    const fileId = numberValue(item.fileId);
    const fileName = stringValue(item.fileName);
    if (fileId === null || fileName === null) {
      continue;
    }
    files.push({
      fileId,
      fileName,
      mimeType: stringValue(item.mimeType) ?? "",
      sizeBytes: numberValue(item.sizeBytes) ?? 0,
      width: numberValue(item.width),
      height: numberValue(item.height),
    });
  }
  return files;
}

function readRouteDraft(state: unknown): RouteDraft | null {
  if (!isRecord(state)) {
    return null;
  }
  const content =
    typeof state.draft === "string" ? state.draft.trim() : "";
  const attachments = readRouteAttachments(state.attachments);
  return content.length > 0 || attachments.length > 0
    ? { content, attachments }
    : null;
}

/**
 * A brand-new conversation's first turn is already streaming (or about to
 * start from route state) while the detail request is still in flight.
 */
function isLiveForThread(
  stream: ChatStreamView | null,
  conversationId: number,
  routeState: unknown,
): boolean {
  if (stream !== null && stream.conversationId === conversationId) {
    return true;
  }
  return readRouteDraft(routeState) !== null;
}

/** The live run's tool steps, when that run belongs to the open conversation. */
function liveToolsFor(
  stream: { readonly conversationId: number; readonly toolCalls: readonly { readonly name: string; readonly data: unknown }[] } | null,
  conversationId: number | null,
): readonly { readonly name: string; readonly data: unknown }[] {
  return stream && stream.conversationId === conversationId
    ? stream.toolCalls
    : NO_LIVE_TOOLS;
}

/** Phone: the inspector drawer is open; desktop: the column is not collapsed. */
function isInspectorOpen(
  narrow: boolean,
  pane: ChatPane,
  collapsed: boolean,
): boolean {
  return narrow ? pane === "inspector" : !collapsed;
}

/**
 * On narrow screens the inspector is a hidden pane most of the time; mount it
 * only when shown so streaming tokens do not re-render it off screen.
 */
function shouldMountInspector(
  narrow: boolean,
  collapsed: boolean,
  pane: ChatPane,
  hasPreview: boolean,
): boolean {
  if (narrow) {
    return pane === "inspector" || hasPreview;
  }
  return !collapsed;
}

/**
 * The retry bar already shows a stream failure's detail and action, so the
 * banner only remains for failures that cannot be retried.
 */
function visibleBannerError(
  lastError: string | null,
  retryState: RetryState,
): string | null {
  if (retryState.retryable && retryState.reason === "stream_failure") {
    return null;
  }
  return lastError;
}

/** The polite live-region message for the current stream state, if any. */
function liveAnnouncementKey(
  stream: ChatStreamView | null,
  outcome: StreamOutcome | null,
): TranslationKey | null {
  if (stream) {
    return stream.status === "waiting"
      ? "chat.live.waitingApproval"
      : "chat.live.responding";
  }
  return outcome ? `chat.live.${outcome}` : null;
}

function ThreadState({
  eyebrow,
  title,
  detail,
  action,
}: {
  readonly eyebrow: string;
  readonly title: string;
  readonly detail?: string;
  readonly action?: ReactNode;
}) {
  return (
    <div className="empty-state chat-thread-state" role="status">
      <p className="mono-label">{eyebrow}</p>
      <h2 className="empty-state__title">{title}</h2>
      {detail ? <p className="empty-state__description">{detail}</p> : null}
      {action ? <div className="empty-state__action">{action}</div> : null}
    </div>
  );
}

/** The persistent archive desk: sessions, stream, and inspector. */
// The page orchestrates conversation queries, streaming, approvals, and three
// coordinated panes; the complexity is in the composition, not a deep branch.
export function ChatPage() {
  const params = useParams<{ conversationId?: string }>();
  const conversationId = parseConversationId(params.conversationId);
  const invalidId =
    params.conversationId !== undefined && conversationId === null;
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const narrow = useMediaQuery(NARROW_QUERY);
  const { t, locale, formatNumber } = useI18n();
  const {
    containerRef,
    inspectorRef,
    ratio,
    collapsed,
    dragging,
    maxWidth,
    currentWidth,
    open: openInspector,
    setCollapsed,
    handlePointerDown,
    handlePointerMove,
    handlePointerUp,
    handlePointerCancel,
    handleKeyDown,
  } = useChatSplit();

  // The desktop rail state is remembered per viewer: `/chat` and
  // `/chat/:id` are separate route elements, so the first send of a new
  // conversation remounts this page and must not re-open a collapsed rail.
  // The phone drawer is transient and always starts closed.
  const [desktopRailOpen, setDesktopRailOpen] = useState(readStoredRailOpen);
  const [phoneDrawerOpen, setPhoneDrawerOpen] = useState(false);
  const drawerOpen = narrow ? phoneDrawerOpen : desktopRailOpen;
  const setDrawerOpen = useCallback(
    (value: boolean | ((current: boolean) => boolean)) => {
      if (narrow) {
        setPhoneDrawerOpen(value);
        return;
      }
      setDesktopRailOpen((current) => {
        const next = typeof value === "function" ? value(current) : value;
        storeRailOpen(next);
        return next;
      });
    },
    [narrow],
  );
  const [pane, setPane] = useState<ChatPane>("thread");
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("telemetry");
  const [previewTarget, setPreviewTarget] = useState<ResourceTarget | null>(null);
  const [previewResource, setPreviewResource] = useState<ResourceMeta | null>(
    null,
  );
  const [pinnedId, setPinnedId] = useState<string | null>(null);
  const [highlightedEntryId, setHighlightedEntryId] = useState<number | null>(
    null,
  );
  // Which compaction cards are open, by compaction run id. It lives here so
  // a card keeps its state when the live card becomes the stored one.
  const [expandedCompactions, setExpandedCompactions] = useState<
    ReadonlyMap<string, boolean>
  >(() => new Map());
  const setCompactionExpanded = useCallback(
    (runId: string, expanded: boolean) => {
      setExpandedCompactions((current) => {
        if ((current.get(runId) ?? false) === expanded) {
          return current;
        }
        const next = new Map(current);
        next.set(runId, expanded);
        return next;
      });
    },
    [],
  );
  // One in-memory draft per conversation, so switching threads and coming
  // back keeps what the reader was writing.
  // A conversation deleted while open hands its unsent text to the new one.
  const [drafts, setDrafts] = useState<DraftMap>(() =>
    writeDraft({}, "new", readCarriedDraft(location.state)),
  );
  const currentDraftKey: DraftKey =
    conversationId === null ? "new" : `${conversationId}`;
  const draft = readDraft(drafts, currentDraftKey);
  const setDraft = useCallback(
    (value: string) => {
      setDrafts((current) => writeDraft(current, currentDraftKey, value));
    },
    [currentDraftKey],
  );
  const composerRef = useRef<ChatComposerHandle>(null);
  const focusComposer = useCallback(() => {
    window.requestAnimationFrame(() => {
      composerRef.current?.focus({ programmatic: true });
    });
  }, []);
  const [composerAttachments, setComposerAttachments] = useState<
    ComposerAttachment[]
  >([]);
  const composerAttachmentsRef = useRef<ComposerAttachment[]>([]);
  const cancelledUploads = useRef<Set<string>>(new Set());
  const uploadControllers = useRef<Map<string, AbortController>>(new Map());
  const attachmentKey = useRef(0);
  const [lastError, setLastError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  // The first message of a new chat, shown at once while the conversation is
  // being created; the new conversation's page then streams the turn.
  const [pendingFirstTurn, setPendingFirstTurn] =
    useState<ChatStreamView | null>(null);
  const [restoring, setRestoring] = useState(false);
  const [historyStateId, setHistoryStateId] = useState<number | null>(null);
  const [historyEntries, setHistoryEntries] = useState<AgentEntrySchema[]>([]);
  const [historyRunStatuses, setHistoryRunStatuses] =
    useState<CompactionRunStatuses>(NO_RUN_STATUSES);
  const [historyCursor, setHistoryCursor] = useState<number | null>(null);
  const [historyHasMore, setHistoryHasMore] = useState<boolean | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const handledRouteDraft = useRef<string | null>(null);
  const handledEntryHash = useRef<string | null>(null);
  const entryHighlightTimer = useRef<number | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const scrollContentRef = useRef<HTMLDivElement>(null);
  const historyInFlightRef = useRef(false);
  const historyRequestIdRef = useRef(0);
  // Scroll metrics captured just before older rows are prepended.
  const olderAnchorRef = useRef<{
    readonly scrollHeight: number;
    readonly scrollTop: number;
  } | null>(null);

  useEffect(() => {
    composerAttachmentsRef.current = composerAttachments;
  }, [composerAttachments]);

  const releasePreview = useCallback((attachment: ComposerAttachment) => {
    if (attachment.previewUrl) {
      URL.revokeObjectURL(attachment.previewUrl);
    }
  }, []);

  /**
   * Drop the composer's chips. A chat upload is already an archive file in
   * the chat-upload folder, so nothing is deleted; an upload still in flight
   * is aborted.
   */
  const clearComposerAttachments = useCallback(() => {
    for (const attachment of composerAttachmentsRef.current) {
      if (attachment.status === "uploading") {
        cancelledUploads.current.add(attachment.key);
      }
      uploadControllers.current.get(attachment.key)?.abort();
      uploadControllers.current.delete(attachment.key);
      releasePreview(attachment);
    }
    composerAttachmentsRef.current = [];
    setComposerAttachments([]);
  }, [releasePreview]);

  useScrollLock(narrow && drawerOpen);

  useEffect(() => {
    if (!narrow || !drawerOpen) {
      return;
    }
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setDrawerOpen(false);
      }
    };
    window.addEventListener("keydown", handleEscape);
    return () => window.removeEventListener("keydown", handleEscape);
  }, [drawerOpen, narrow, setDrawerOpen]);

  // Pins and previews belong to one conversation, so a route change resets
  // the inspector instead of carrying a stale selection across threads.
  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    setPinnedId(null);
    setPreviewTarget(null);
    setPreviewResource(null);
    setInspectorTab("telemetry");
    setLastError(null);
    setPane("thread");
    clearComposerAttachments();
  }, [conversationId, clearComposerAttachments]);
  /* eslint-enable react-hooks/set-state-in-effect */

  useEffect(
    () => () => {
      clearComposerAttachments();
    },
    [clearComposerAttachments],
  );

  useEffect(() => {
    const handlePageHide = () => {
      clearComposerAttachments();
    };
    window.addEventListener("pagehide", handlePageHide);
    return () => window.removeEventListener("pagehide", handlePageHide);
  }, [clearComposerAttachments]);

  // Polled while the page is visible, so a schedule's first firing (a new
  // conversation) and the unread marker appear without a refresh.
  const conversationsQuery = useListAgentConversations(
    { status: "active", limit: 100 },
    { query: { refetchInterval: CONVERSATION_LIST_POLL_MS } },
  );
  const refetchConversations = conversationsQuery.refetch;
  // Opening a conversation is one `/view` request that seeds the detail,
  // active run, approvals, and web sources caches below. Those queries wait
  // for it, then refresh one by one (after a turn, an approval, a poll).
  const view = useConversationView(conversationId, PAGE_SIZE);
  const opened = view.opened;
  const conversationQuery = useGetAgentConversation(
    conversationId ?? 0,
    { limit: PAGE_SIZE },
    {
      query: {
        enabled: opened,
        retry: false,
      },
    },
  );
  const conversationLoading = conversationQuery.isLoading || view.loading;
  const approvalsQuery = useListAgentApprovals(
    conversationId ?? 0,
    { status: "pending" },
    {
      query: {
        enabled: opened,
        retry: false,
      },
    },
  );
  const scheduledConversations = useScheduleConversations();
  // Conversation ids start at 1, so a new chat (no id) never names a schedule.
  const headerSchedule = scheduledConversations.get(conversationId ?? 0) ?? null;
  // A schedule's newer run, or its deletion, expires a waiting approval. The
  // card stays in the transcript, after the step that asked, saying why.
  const expiredApprovalsQuery = useListAgentApprovals(
    conversationId ?? 0,
    { status: "expired" },
    {
      query: {
        enabled: opened,
        retry: false,
      },
    },
  );
  const createConversation = useCreateAgentConversation();
  const updateConversation = useUpdateAgentConversation();
  const forkConversation = useForkAgentConversation();
  const toast = useToast();
  const [forkingEntryId, setForkingEntryId] = useState<number | null>(null);
  // Approvals the reader just pressed. Their cards leave the stream at once and
  // the resumed live turn shows the write in their place; the ids clear once
  // the resolution settles and the approvals list has been refetched.
  const [resolvingApprovalIds, setResolvingApprovalIds] = useState<
    ReadonlySet<number>
  >(() => new Set());

  // The chip turns ready only once the worker has indexed the file, so the
  // agent never reads a file that is still `file_indexing`.
  const followIngest = useCallback(
    async (key: string, jobId: number, signal: AbortSignal) => {
      const patch = (change: Partial<ComposerAttachment>) =>
        setComposerAttachments((current) =>
          current.map((attachment) =>
            attachment.key === key ? { ...attachment, ...change } : attachment,
          ),
        );
      try {
        const initial = await getIngestJob(jobId, { signal });
        await watchIngestJob(jobId, initial, {
          signal,
          onUpdate: (job) => patch({ ingestPct: ingestPercent(job) }),
        });
        patch({ status: "ready", ingestPct: 100 });
      } catch (error) {
        // Removed or cleared chips abort the watch; nothing left to update.
        if (signal.aborted || isUploadAbortError(error)) {
          return;
        }
        const detail = describeError(error);
        patch({ status: "error", error: detail, ingestPct: null });
        toast.error(detail);
      }
    },
    [toast],
  );

  const addFiles = useCallback(
    (files: File[]) => {
      const named = files.map(nameClipboardImage);
      const supported = named.filter(isChatUploadFile);
      if (supported.length < named.length) {
        toast.info(t("chat.attachments.unsupported"));
      }
      const available = MAX_CHAT_FILES_PER_MESSAGE - composerAttachments.length;
      if (supported.length > available) {
        toast.info(
          t("chat.attachments.limit", {
            count: formatNumber(MAX_CHAT_FILES_PER_MESSAGE),
          }),
        );
      }
      const accepted = supported.slice(0, Math.max(0, available)).map((file) => ({
        file,
        key: `chat-upload-${Date.now()}-${attachmentKey.current++}`,
      }));
      if (accepted.length === 0) {
        return;
      }
      const pending: ComposerAttachment[] = accepted.map((item) => ({
        key: item.key,
        status: "uploading",
        fileName: item.file.name,
        mimeType: item.file.type,
        sizeBytes: item.file.size,
        progress: 0,
        ingestPct: null,
        previewUrl: isChatImageFile(item.file)
          ? URL.createObjectURL(item.file)
          : null,
        file: null,
        error: null,
      }));
      setComposerAttachments((current) => [...current, ...pending]);
      for (const item of accepted) {
        const controller = new AbortController();
        uploadControllers.current.set(item.key, controller);
        void uploadChatFile({
          file: item.file,
          signal: controller.signal,
          onProgress: (percent) => {
            setComposerAttachments((current) =>
              current.map((attachment) =>
                attachment.key === item.key
                  ? { ...attachment, progress: percent }
                  : attachment,
              ),
            );
          },
        })
          .then((uploaded) => {
            void queryClient.invalidateQueries({
              queryKey: getGetChatUploadFolderQueryKey(),
            });
            if (cancelledUploads.current.delete(item.key)) {
              // The file is in the chat-upload folder; it is just not sent.
              return;
            }
            setComposerAttachments((current) =>
              current.map((attachment) =>
                attachment.key === item.key
                  ? {
                      ...attachment,
                      status: "processing",
                      progress: 100,
                      file: chatFileView(uploaded),
                    }
                  : attachment,
              ),
            );
            return followIngest(item.key, uploaded.job_id, controller.signal);
          })
          .catch((error: unknown) => {
            const cancelled = cancelledUploads.current.delete(item.key);
            if (cancelled || isUploadAbortError(error)) {
              return;
            }
            const detail = describeError(error);
            setComposerAttachments((current) =>
              current.map((attachment) =>
                attachment.key === item.key
                  ? { ...attachment, status: "error", error: detail }
                  : attachment,
              ),
            );
            toast.error(detail);
          })
          .finally(() => {
            uploadControllers.current.delete(item.key);
          });
      }
    },
    [composerAttachments.length, followIngest, formatNumber, queryClient, t, toast],
  );

  const removeAttachment = useCallback(
    (key: string) => {
      const current = composerAttachmentsRef.current;
      const target = current.find((attachment) => attachment.key === key);
      if (target) {
        if (target.status === "uploading") {
          cancelledUploads.current.add(key);
        }
        uploadControllers.current.get(key)?.abort();
        uploadControllers.current.delete(key);
        releasePreview(target);
      }
      const next = current.filter((attachment) => attachment.key !== key);
      composerAttachmentsRef.current = next;
      setComposerAttachments(next);
    },
    [releasePreview],
  );
  const openUploadsFolder = useCallback(() => {
    void getChatUploadFolder()
      .then(({ folder }) => {
        if (folder) {
          navigate(libraryFolderUrl(folder.path));
        } else {
          toast.info(t("chat.attachments.noFolder"));
        }
      })
      .catch((error: unknown) => {
        toast.error(describeError(error));
      });
  }, [navigate, t, toast]);

  const readyAttachments = useMemo(
    () =>
      composerAttachments.flatMap((attachment) =>
        attachment.status === "ready" && attachment.file ? [attachment.file] : [],
      ),
    [composerAttachments],
  );
  const attachmentsPending = !attachmentsAllReady(composerAttachments);

  // Persist only the route id; the transcript itself never touches storage.
  useEffect(() => {
    if (conversationId !== null) {
      rememberLastChatConversation(conversationId);
    }
  }, [conversationId]);

  const missingAction = useMissingConversation({
    conversationId,
    detail: conversationQuery,
    draft,
  });

  const stickRef = useRef<() => void>(() => undefined);
  const handleStreamError = useCallback((message: string) => {
    stickRef.current();
    setLastError(message);
  }, []);
  const {
    stream,
    isStreaming,
    start,
    retry,
    compact,
    resolveApproval,
    attach,
    stop,
    detach,
    attachedRunId,
    outcome,
  } = useChatStream(handleStreamError);

  // Leaving the page or switching threads disconnects the stream, which the
  // backend records as a stopped run, so a pathname change asks first.
  // Hash-only changes (`#entry-N`) and same-path state rewrites pass.
  const shouldBlock = useCallback<BlockerFunction>(
    ({ currentLocation, nextLocation }) =>
      isStreaming &&
      attachedRunId === null &&
      currentLocation.pathname !== nextLocation.pathname,
    [attachedRunId, isStreaming],
  );
  const blocker = useBlocker(shouldBlock);
  const stayOnRun = useCallback(() => {
    if (blocker.state === "blocked") {
      blocker.reset();
    }
  }, [blocker]);
  const leaveRun = useCallback(() => {
    if (blocker.state === "blocked") {
      stop();
      blocker.proceed();
    }
  }, [blocker, stop]);

  useEffect(() => {
    // A headless run keeps going on the server, so leaving never loses it.
    if (!isStreaming || attachedRunId !== null) {
      return;
    }
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [attachedRunId, isStreaming]);

  // Close the live view when the selected thread changes or the page unmounts:
  // a request-bound run is aborted, a headless run keeps going.
  useEffect(() => {
    stickRef.current();
    return () => detach();
  }, [conversationId, detach]);

  const sendMessage = useCallback(
    (id: number, content: string) => {
      const trimmed = content.trim();
      if (
        (trimmed.length === 0 && readyAttachments.length === 0) ||
        isStreaming ||
        attachmentsPending
      ) {
        return;
      }
      stickRef.current();
      setLastError(null);
      setPinnedId(null);
      setDraft("");
      clearComposerAttachments();
      void start(id, trimmed, undefined, readyAttachments).then((busy) => {
        // A background run held the conversation: give the text back so the
        // person can send it once the run ends.
        if (busy) {
          setDraft(trimmed);
        }
      });
    },
    [
      attachmentsPending,
      clearComposerAttachments,
      isStreaming,
      readyAttachments,
      setDraft,
      start,
    ],
  );

  useEffect(() => {
    if (conversationId === null) {
      return;
    }
    const routeDraft = readRouteDraft(location.state);
    if (!routeDraft) {
      return;
    }
    const key = `${conversationId}:${routeDraft.content}:${routeDraft.attachments
      .map((attachment) => attachment.fileId)
      .join(",")}`;
    if (handledRouteDraft.current === key) {
      return;
    }
    handledRouteDraft.current = key;
    navigate(location.pathname, { replace: true, state: null });
    setLastError(null);
    setPinnedId(null);
    setDraft("");
    clearComposerAttachments();
    void start(
      conversationId,
      routeDraft.content,
      undefined,
      routeDraft.attachments,
    );
    // The message request is already on its way; the rail learns of the new
    // conversation after it, never ahead of it.
    void invalidateConversationList(queryClient);
  }, [
    clearComposerAttachments,
    conversationId,
    location.pathname,
    location.state,
    navigate,
    queryClient,
    setDraft,
    start,
  ]);

  const routeDraftStream = useMemo(() => {
    const routeDraft =
      conversationId === null ? null : readRouteDraft(location.state);
    return routeDraft && conversationId !== null
      ? createStreamView(
          conversationId,
          routeDraft.content,
          routeDraft.attachments,
          null,
        )
      : null;
  }, [conversationId, location.state]);

  const conversation = conversationQuery.data ?? null;

  // Headless runs (a schedule's firing, a wake-up) and new background
  // activity reach the open page by polling while it is visible.
  const activeRun = useConversationLiveSync({
    conversationId,
    opened,
    streaming: isStreaming,
    conversation,
    conversationUpdatedAt: conversationQuery.dataUpdatedAt,
    listRows: conversationsQuery.data?.resources,
  });
  const lastAttachedRun = useRef<number | null>(null);
  useEffect(() => {
    if (
      conversationId === null ||
      activeRun === null ||
      !activeRun.headless ||
      activeRun.status !== "running" ||
      activeRun.conversation_id !== conversationId ||
      !shouldAttach({
        activeRunId: activeRun.id,
        attachedRunId: lastAttachedRun.current,
        requestBoundStreaming: isStreaming,
      })
    ) {
      return;
    }
    lastAttachedRun.current = activeRun.id;
    void attach(conversationId, activeRun.id);
  }, [activeRun, attach, conversationId, isStreaming]);

  // Opening a conversation clears its unread marker; so does a background run
  // that finishes while the person is looking at it.
  const unread = conversation?.unread === true;
  useEffect(() => {
    if (conversationId === null || !unread || isStreaming) {
      return;
    }
    if (typeof document !== "undefined" && document.hidden) {
      return;
    }
    void markAgentConversationSeen(conversationId)
      .then(() => invalidateConversationList(queryClient))
      .then(() => conversationQuery.refetch())
      .catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationId, isStreaming, unread]);
  const archived = conversation?.status === "archived";
  const modelChoice = useModelChoice(conversationId, conversation, headerSchedule);
  const resetModelChoice = modelChoice.resetPending;
  const baseEntries = conversation?.entries ?? NO_ENTRIES;
  const historyForCurrent = historyStateId === conversationId;
  const retainedEntries = historyForCurrent ? historyEntries : NO_ENTRIES;
  const entries = useMemo(
    () => mergeEntries(retainedEntries, baseEntries),
    [baseEntries, retainedEntries],
  );

  // `[web:wN]` chips resolve from the conversation's numbered web pages; the
  // loaded and live tool results fill gaps (forks, or a run still streaming).
  const webSourcesQuery = useListAgentWebSources(conversationId ?? 0, {
    query: { enabled: opened, staleTime: 30_000, retry: false },
  });
  const liveTools = liveToolsFor(stream, conversationId);
  const webSources = useMemo(
    () =>
      mergeWebSources(
        webSourcesQuery.data ?? [],
        webSourcesFromEntries(entries, liveTools),
      ),
    [entries, liveTools, webSourcesQuery.data],
  );

  // The detail endpoint now returns the newest page. Keep every page the reader
  // has already seen so a later refetch cannot drop the tail that moved out of
  // the page window, and reset the accumulated history on a conversation change.
  /* eslint-disable react-hooks/set-state-in-effect -- paged server rows are accumulated here */
  useEffect(() => {
    historyRequestIdRef.current += 1;
    historyInFlightRef.current = false;
    setHistoryStateId(conversationId);
    setHistoryEntries([]);
    setHistoryRunStatuses(NO_RUN_STATUSES);
    setHistoryCursor(null);
    setHistoryHasMore(null);
    setHistoryLoading(false);
    setHistoryError(null);
  }, [conversationId]);

  useEffect(() => {
    if (
      conversationId === null ||
      conversation?.id !== conversationId ||
      historyStateId !== conversationId
    ) {
      return;
    }
    setHistoryEntries((current) => mergeEntries(current, baseEntries));
  }, [baseEntries, conversation, conversationId, historyStateId]);
  /* eslint-enable react-hooks/set-state-in-effect */

  // How each run that wrote a compaction turn stands; the newest page wins.
  const latestRunStatuses = conversation?.compaction_run_statuses;
  const compactionRunStatuses = useMemo<CompactionRunStatuses>(
    () =>
      historyForCurrent
        ? { ...historyRunStatuses, ...latestRunStatuses }
        : (latestRunStatuses ?? NO_RUN_STATUSES),
    [historyForCurrent, historyRunStatuses, latestRunStatuses],
  );
  // Poll only while a compaction turn is unsettled: its run is still running
  // and no boundary carries its run key yet. Once the boundary exists, the
  // rest of the message run streams or refetches as usual.
  const storedCompactionRunning = useMemo(
    () => hasUnsettledCompaction(entries, latestRunStatuses ?? NO_RUN_STATUSES),
    [entries, latestRunStatuses],
  );
  const refetchConversation = conversationQuery.refetch;
  // The chat cannot reattach to a run it did not start, so a compaction turn
  // still running on the server is followed by refetching until it settles.
  useEffect(() => {
    if (!storedCompactionRunning || isStreaming || conversationId === null) {
      return;
    }
    const timer = window.setInterval(() => {
      void refetchConversation();
    }, RUNNING_COMPACTION_POLL_MS);
    return () => window.clearInterval(timer);
  }, [conversationId, isStreaming, refetchConversation, storedCompactionRunning]);

  const memoryTitles = useMemo(
    () =>
      buildMemoryTitles(
        entries,
        (stream?.toolCalls ?? []).map((tool) => tool.data),
      ),
    [entries, stream?.toolCalls],
  );
  const sharedFileLinks = useMemo(
    () =>
      buildSharedFileLinks(
        entries,
        (stream?.toolCalls ?? []).map((tool) => tool.data),
      ),
    [entries, stream?.toolCalls],
  );
  const transcript = useMemo(
    () => transcriptText(entries, locale),
    [entries, locale],
  );
  const retryState = useMemo(
    () =>
      readRetryState(
        entries,
        lastError ? { detail: lastError } : null,
        locale,
      ),
    [entries, lastError, locale],
  );
  const openApprovals = useMemo(
    () =>
      conversationId === null || approvalsQuery.data === undefined
        ? []
        : approvalsQuery.data.resources,
    [approvalsQuery.data, conversationId],
  );
  const expiredApprovals = useMemo(
    () =>
      (expiredApprovalsQuery.data?.resources ?? []).filter(
        (approval) => expiredApprovalKey(approval) !== null,
      ),
    [expiredApprovalsQuery.data],
  );
  const pendingApprovals = useMemo(
    () =>
      openApprovals.filter(
        (approval) => !resolvingApprovalIds.has(approval.id),
      ),
    [openApprovals, resolvingApprovalIds],
  );
  // A call with an open approval is shown by its approval card or, once
  // pressed, by the live turn, so the transcript drops its waiting chip.
  const approvalCallIds = useMemo(
    () => new Set(openApprovals.map((approval) => approval.tool_call_id)),
    [openApprovals],
  );
  const waitingForApproval = pendingApprovals.length > 0;

  const persistedTrace = useMemo(
    () => buildPersistedWorkTrace(entries),
    [entries],
  );
  const trace = useMemo(
    () => mergeWorkTrace(persistedTrace, stream),
    [persistedTrace, stream],
  );

  const handleResolveApproval = useCallback(
    (
      approval: AgentApprovalSchema,
      decision: "approve" | "reject",
      grants?: readonly ScheduleGrant[],
    ) => {
      if (conversationId === null || isStreaming) {
        return;
      }
      stickRef.current();
      setLastError(null);
      setPinnedId(null);
      setResolvingApprovalIds((current) => new Set(current).add(approval.id));
      // The conversation continues in the live turn; nothing waits on this
      // promise. A failed request surfaces through the stream error banner
      // and the refetched approvals list restores a still-open card.
      void resolveApproval(conversationId, approval, decision, grants).finally(() => {
        setResolvingApprovalIds((current) => {
          const next = new Set(current);
          next.delete(approval.id);
          return next;
        });
      });
    },
    [conversationId, isStreaming, resolveApproval],
  );

  const forkAtEntry = useCallback(
    async (entryId: number) => {
      if (
        conversationId === null ||
        archived ||
        isStreaming ||
        forkingEntryId !== null
      ) {
        return;
      }
      setForkingEntryId(entryId);
      try {
        const forked = await forkConversation.mutateAsync({
          conversationId,
          data: { at_entry_id: entryId },
        });
        await invalidateConversationList(queryClient);
        toast.success(
          t("chat.page.forkToast", { entryId: formatNumber(entryId) }),
        );
        navigate(`/chat/${forked.id}`);
      } catch (error) {
        toast.error(describeError(error));
      } finally {
        setForkingEntryId(null);
      }
    },
    [
      archived,
      conversationId,
      forkConversation,
      forkingEntryId,
      formatNumber,
      isStreaming,
      navigate,
      queryClient,
      t,
      toast,
    ],
  );
  const handleForkEntry = useCallback(
    (entryId: number) => {
      void forkAtEntry(entryId);
    },
    [forkAtEntry],
  );

  const hasOlder =
    historyHasMore === null
      ? (conversation?.entries_has_previous ?? false)
      : historyHasMore;
  const olderCursor =
    historyHasMore === null
      ? (conversation?.entries_previous_before_id ?? null)
      : historyCursor;
  const loadingOlder = historyLoading;
  const olderLoadError = historyForCurrent ? historyError : null;
  const streamToolCount = stream?.toolCalls.length ?? 0;
  const streamTextLength = stream?.assistantText.length ?? 0;
  const streamDraftLength = draftArgumentsLength(stream?.segments ?? []);
  const streamingActive = stream !== null;

  const followVersion = [
    conversationId,
    entries.length,
    lastError,
    pendingApprovals.length,
    streamingActive,
    streamTextLength,
    streamDraftLength,
    streamToolCount,
  ].join("|");
  const follow = useStickToBottom(scrollRef, scrollContentRef, followVersion);
  useEffect(() => {
    stickRef.current = follow.stick;
  }, [follow.stick]);

  // Older pages are prepended; restore the reader's distance from the bottom
  // before paint so the visible message stays put in every browser.
  useLayoutEffect(() => {
    const anchor = olderAnchorRef.current;
    const scroll = scrollRef.current;
    if (!anchor || !scroll) {
      return;
    }
    olderAnchorRef.current = null;
    scroll.scrollTop = anchoredScrollTop(anchor, scroll.scrollHeight);
  }, [entries.length]);

  // A history citation deep-links to one message. The target may arrive with
  // the first conversation page, so `entries` is a dependency; the handled key
  // then prevents later streaming updates from scrolling the reader away.
  // Entries outside the loaded page are not fetched here: the reader can use
  // the existing "load more" control and the hash stays in the URL.
  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    const match = ENTRY_HASH.exec(location.hash);
    const parsedId = match ? Number(match[1]) : NaN;
    const targetId =
      Number.isSafeInteger(parsedId) && parsedId > 0 ? parsedId : null;
    if (targetId === null) {
      handledEntryHash.current = null;
      setHighlightedEntryId(null);
      return;
    }
    const key = `${conversationId ?? 0}:${location.hash}`;
    if (handledEntryHash.current === key) {
      return;
    }
    // Wait until the entry is actually in the rendered page before scrolling.
    const targetEntry = entries.find((entry) => entry.id === targetId);
    if (!targetEntry) {
      return;
    }
    let anchorId = entryAnchorId(targetEntry);
    let target = document.getElementById(`entry-${anchorId}`);
    const runId = compactionRunId(targetEntry);
    if (!target && runId !== null) {
      // A step inside a collapsed compaction card is rendered only once the
      // card opens; open it, and this effect runs again with the step there.
      if (expandedCompactions.get(runId) !== true) {
        setCompactionExpanded(runId, true);
        return;
      }
      // An entry the open card does not show on its own (its request) lands
      // on the card itself.
      const card = Array.from(
        document.querySelectorAll<HTMLElement>("[data-compaction-run]"),
      ).find((element) => element.dataset.compactionRun === runId);
      const cardEntryId = Number(card?.id.replace("entry-", ""));
      if (card && Number.isSafeInteger(cardEntryId)) {
        target = card;
        anchorId = cardEntryId;
      }
    }
    if (!target) {
      return;
    }
    handledEntryHash.current = key;
    follow.unstick();
    target.scrollIntoView({ block: "center" });
    setHighlightedEntryId(anchorId);
    if (entryHighlightTimer.current !== null) {
      window.clearTimeout(entryHighlightTimer.current);
    }
    entryHighlightTimer.current = window.setTimeout(() => {
      setHighlightedEntryId(null);
      entryHighlightTimer.current = null;
    }, ENTRY_HIGHLIGHT_MS);
  }, [
    conversationId,
    entries,
    expandedCompactions,
    follow,
    location.hash,
    setCompactionExpanded,
  ]);
  /* eslint-enable react-hooks/set-state-in-effect */

  useEffect(
    () => () => {
      if (entryHighlightTimer.current !== null) {
        window.clearTimeout(entryHighlightTimer.current);
        entryHighlightTimer.current = null;
      }
    },
    [],
  );

  const submit = async (value: string) => {
    const trimmed = value.trim();
    if (attachmentsPending) {
      return;
    }
    if (trimmed.length === 0 && readyAttachments.length === 0) {
      return;
    }
    setLastError(null);
    setPinnedId(null);

    if (conversationId === null) {
      if (creating) {
        return;
      }
      setCreating(true);
      // The message shows at once, like every later one; the text comes back
      // to the composer if the conversation cannot be created.
      setPendingFirstTurn(
        createStreamView(0, trimmed, readyAttachments, null),
      );
      setDraft("");
      try {
        const created = await createConversation.mutateAsync({
          data: {
            title:
              titleFromMessage(trimmed) ||
              t("chat.attachments.fileConversationTitle"),
            // The companion persona and lore are frozen in this language.
            locale,
            // The model chosen before the first message.
            ...createEndpointField(modelChoice.pendingEndpointId),
          },
        });
        // A new conversation is empty: its page opens from these caches and
        // sends the message without reading anything first.
        seedNewConversation(queryClient, created, PAGE_SIZE);
        clearComposerAttachments();
        navigate(`/chat/${created.id}`, {
          replace: true,
          state: { draft: trimmed, attachments: readyAttachments },
        });
      } catch (error) {
        setDraft(trimmed);
        setLastError(describeError(error));
      } finally {
        setCreating(false);
        setPendingFirstTurn(null);
      }
      return;
    }

    sendMessage(conversationId, trimmed);
  };

  const handleRetryRun = useCallback(() => {
    if (conversationId === null || !retryState.retryable) {
      return;
    }
    follow.stick();
    setLastError(null);
    setPinnedId(null);
    void retry(conversationId, retryState.lastUserText);
  }, [
    conversationId,
    follow,
    retry,
    retryState.lastUserText,
    retryState.retryable,
  ]);

  // A manual compaction streams through the same live turn as a message, so
  // its card shows progress, Stop works, and the transcript is refetched.
  const handleCompact = useCallback(
    (id: number) => {
      if (isStreaming) {
        return;
      }
      follow.stick();
      setLastError(null);
      setPinnedId(null);
      void compact(id);
    },
    [compact, follow, isStreaming],
  );

  const loadOlder = async () => {
    if (
      conversationId === null ||
      olderCursor === null ||
      historyInFlightRef.current
    ) {
      return;
    }
    const requestId = historyRequestIdRef.current + 1;
    historyRequestIdRef.current = requestId;
    historyInFlightRef.current = true;
    follow.unstick();
    setHistoryStateId(conversationId);
    setHistoryLoading(true);
    setHistoryError(null);
    try {
      const page = await listAgentEntries(conversationId, {
        before_id: olderCursor,
        limit: PAGE_SIZE,
      });
      if (historyRequestIdRef.current !== requestId) {
        return;
      }
      const scroll = scrollRef.current;
      olderAnchorRef.current = scroll
        ? { scrollHeight: scroll.scrollHeight, scrollTop: scroll.scrollTop }
        : null;
      setHistoryEntries((current) =>
        mergeEntries(historyForCurrent ? current : baseEntries, page.entries),
      );
      const pageStatuses = page.compaction_run_statuses;
      if (pageStatuses !== undefined) {
        setHistoryRunStatuses((current) => ({ ...pageStatuses, ...current }));
      }
      setHistoryCursor(page.previous_before_id ?? null);
      setHistoryHasMore(page.has_previous ?? false);
    } catch (error) {
      if (historyRequestIdRef.current !== requestId) {
        return;
      }
      setHistoryError(describeError(error));
    } finally {
      if (historyRequestIdRef.current === requestId) {
        historyInFlightRef.current = false;
        setHistoryLoading(false);
      }
    }
  };

  const startNewConversation = useCallback(() => {
    clearLastChatConversation();
    clearComposerAttachments();
    setDraft("");
    setLastError(null);
    setPinnedId(null);
    setPreviewTarget(null);
    setPreviewResource(null);
    setInspectorTab("telemetry");
    setPane("thread");
    resetModelChoice();
    if (narrow) {
      setDrawerOpen(false);
    }
    navigate("/chat");
    focusComposer();
  }, [
    clearComposerAttachments,
    focusComposer,
    resetModelChoice,
    navigate,
    narrow,
    setDraft,
    setDrawerOpen,
  ]);

  const handleNavigate = useCallback(() => {
    setPane("thread");
    if (narrow) {
      setDrawerOpen(false);
    }
  }, [narrow, setDrawerOpen]);

  const toggleDrawer = useCallback(() => {
    setDrawerOpen((value) => !value);
  }, [setDrawerOpen]);

  const closeDrawer = useCallback(() => {
    setDrawerOpen(false);
  }, [setDrawerOpen]);

  const retryConversations = useCallback(() => {
    void refetchConversations();
  }, [refetchConversations]);

  const revealInspector = useCallback(() => {
    openInspector();
    if (narrow) {
      setPane("inspector");
      setDrawerOpen(false);
    }
  }, [narrow, openInspector, setDrawerOpen]);

  const openFilePreview = useCallback(
    (fileId: number, chunk: number | null) => {
      setPreviewTarget({ type: "file", id: fileId, chunk, title: null });
      setInspectorTab("preview");
      revealInspector();
    },
    [revealInspector],
  );

  const openMemoryPreview = useCallback(
    (memoryId: number, title: string | null) => {
      setPreviewTarget({ type: "memory", id: memoryId, chunk: null, title });
      setInspectorTab("preview");
      revealInspector();
    },
    [revealInspector],
  );

  const handleOpenCitation = useCallback(
    (token: CitationToken) => {
      if (token.kind === "file") {
        // A file shared with this account is not in its own library: it
        // opens in Shared with me, read-only.
        const shared = sharedFileLinks.get(token.id);
        if (shared) {
          navigate(shared);
          return;
        }
        openFilePreview(token.id, token.chunk);
        return;
      }
      if (token.kind === "memory") {
        openMemoryPreview(token.id, memoryTitles.get(token.id) ?? null);
      }
    },
    [memoryTitles, navigate, openFilePreview, openMemoryPreview, sharedFileLinks],
  );

  const handleOpenResource = useCallback((resource: ResourceMeta) => {
    if (resource.resourceId === null) {
      return;
    }
    setPreviewResource(resource);
  }, []);

  const handleSelectTrace = useCallback(
    (traceId: string) => {
      setPinnedId(traceId);
      setInspectorTab("telemetry");
      revealInspector();
    },
    [revealInspector],
  );

  const handleFollow = useCallback(() => {
    setPinnedId(null);
  }, []);

  const focusInspectorToggle = useCallback(() => {
    window.requestAnimationFrame(() => {
      document.getElementById(INSPECTOR_TOGGLE_ID)?.focus();
    });
  }, []);

  // On a phone the inspector is a slide-over drawer above the thread; on a
  // desktop it is the resizable right column.
  const collapseInspector = useCallback(() => {
    if (narrow) {
      setPane("thread");
      focusInspectorToggle();
      return;
    }
    setCollapsed(true);
  }, [focusInspectorToggle, narrow, setCollapsed]);

  const inspectorOpen = isInspectorOpen(narrow, pane, collapsed);
  const toggleInspector = useCallback(() => {
    if (narrow) {
      setPane((current) => (current === "inspector" ? "thread" : "inspector"));
      setDrawerOpen(false);
      return;
    }
    if (collapsed) {
      openInspector();
    } else {
      setCollapsed(true);
    }
  }, [collapsed, narrow, openInspector, setCollapsed, setDrawerOpen]);

  useEffect(() => {
    if (!narrow || pane !== "inspector") {
      return;
    }
    const frame = window.requestAnimationFrame(() => {
      inspectorRef.current?.focus();
    });
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) {
        setPane("thread");
        focusInspectorToggle();
      }
    };
    window.addEventListener("keydown", handleEscape);
    return () => {
      window.cancelAnimationFrame(frame);
      window.removeEventListener("keydown", handleEscape);
    };
  }, [focusInspectorToggle, inspectorRef, narrow, pane]);

  const renameConversation = useCallback(
    async (title: string) => {
      if (conversationId === null) {
        return;
      }
      try {
        await updateConversation.mutateAsync({
          conversationId,
          data: { title },
        });
        await invalidateConversation(queryClient, conversationId);
      } catch (error) {
        toast.error(describeError(error));
        throw error;
      }
    },
    [conversationId, queryClient, toast, updateConversation],
  );

  const restoreThread = async () => {
    if (conversationId === null || restoring) {
      return;
    }
    setRestoring(true);
    try {
      await updateConversation.mutateAsync({
        conversationId,
        data: { status: "active" },
      });
      await invalidateConversation(queryClient, conversationId);
      setLastError(null);
    } catch (error) {
      setLastError(describeError(error));
    } finally {
      setRestoring(false);
    }
  };

  // Pending approvals and the live turn trail the persisted transcript. An
  // approval requested by the live run (a pending save_memory, for example)
  // belongs to that run's turn, so it follows the live user message and steps.
  const liveApprovals = splitLiveApprovals(pendingApprovals, stream);
  // Until the route draft's turn starts (one effect later), the message it
  // carries is already shown, so the bubble never blinks out on navigation.
  const shownStream = stream ?? routeDraftStream;
  const liveTail = (
    <>
      <ApprovalStack
        approvals={liveApprovals.before}
        disabled={isStreaming}
        archived={archived}
        onResolve={handleResolveApproval}
      />
      {shownStream ? (
        <StreamingTurn
          stream={shownStream}
          memoryTitles={memoryTitles}
          selectedTraceId={pinnedId}
          onSelectTrace={handleSelectTrace}
          onOpenCitation={handleOpenCitation}
          onOpenResource={handleOpenResource}
          expandedCompactions={expandedCompactions}
          onCompactionExpandedChange={setCompactionExpanded}
        />
      ) : null}
      <ApprovalStack
        approvals={liveApprovals.after}
        disabled={isStreaming}
        archived={archived}
        onResolve={handleResolveApproval}
      />
    </>
  );

  const threadContent = () => {
    if (invalidId) {
      return (
        <ThreadState
          eyebrow={t("chat.page.invalidEyebrow")}
          title={t("chat.page.invalidTitle")}
          detail={t("chat.page.invalidDetail")}
          action={
            <ButtonLink
              to="/chat"
              variant="ink"
              size="sm"
              onClick={() => clearLastChatConversation()}
            >
              {t("chat.page.backToChat")}
            </ButtonLink>
          }
        />
      );
    }
    if (conversationId === null) {
      if (pendingFirstTurn) {
        return (
          <StreamingTurn
            stream={pendingFirstTurn}
            memoryTitles={memoryTitles}
            selectedTraceId={pinnedId}
            onSelectTrace={handleSelectTrace}
            onOpenCitation={handleOpenCitation}
            onOpenResource={handleOpenResource}
            expandedCompactions={expandedCompactions}
            onCompactionExpandedChange={setCompactionExpanded}
          />
        );
      }
      return (
        <ChatIntro
          onSuggestion={(text) => {
            setDraft(text);
            focusComposer();
          }}
          disabled={creating}
        />
      );
    }
    if (conversationLoading || missingAction === "new") {
      // Render the live first turn instead of flashing the loading card.
      if (isLiveForThread(stream, conversationId, location.state)) {
        return <div className="chat-thread-flow">{liveTail}</div>;
      }
      return (
        <ThreadState
          eyebrow={t("chat.page.loadingEyebrow")}
          title={t("chat.page.loadingTitle")}
          detail={t("chat.page.loadingDetail")}
        />
      );
    }
    if (missingAction === "not-found-screen") {
      return (
        <ThreadState
          eyebrow={t("chat.page.notFoundEyebrow")}
          title={t("chat.page.notFoundTitle")}
          action={
            <div className="chat-thread-state__actions">
              <Button variant="ink" size="sm" onClick={startNewConversation}>
                {t("chat.header.newConversation")}
              </Button>
              {drawerOpen ? null : (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setDrawerOpen(true)}
                >
                  {t("chat.page.notFoundBrowse")}
                </Button>
              )}
            </div>
          }
        />
      );
    }
    if (conversationQuery.isError) {
      return (
        <ThreadState
          eyebrow={t("chat.page.errorEyebrow")}
          title={t("chat.page.errorTitle")}
          detail={describeError(conversationQuery.error)}
          action={
            <div className="chat-thread-state__actions">
              <Button
                variant="secondary"
                size="sm"
                onClick={() => void conversationQuery.refetch()}
              >
                {t("chat.page.tryAgain")}
              </Button>
              <ButtonLink
                to="/chat"
                variant="ink"
                size="sm"
                onClick={() => clearLastChatConversation()}
              >
                {t("chat.page.backToChat")}
              </ButtonLink>
            </div>
          }
        />
      );
    }
    if (!conversation) {
      return null;
    }

    return (
      <>
        {hasOlder ? (
          <div className="chat-thread__more chat-thread__more--older">
            <Button
              variant="secondary"
              size="sm"
              onClick={() => void loadOlder()}
              disabled={loadingOlder}
            >
              {loadingOlder ? (
                <>
                  <Loader size={14} label={t("chat.page.loadingMoreLabel")} />
                  {t("chat.page.loadingMore")}
                </>
              ) : (
                <>
                  <Icon name="arrow-up" size={14} />
                  {t("chat.page.loadMore")}
                </>
              )}
            </Button>
          </div>
        ) : null}
        {olderLoadError ? (
          <p className="chat-thread__more-error" role="alert">
            {t("chat.page.moreError")}{" "}
            <button type="button" onClick={() => void loadOlder()}>
              {t("chat.page.moreErrorRetry")}
            </button>
          </p>
        ) : null}
        {/* The live tail joins the transcript's flow, so a run that has not
            written yet sits one entry gap below the last entry, exactly where
            its stored reply lands when it settles. */}
        <div className="chat-thread-flow">
          <ChatThread
            entries={entries}
            memoryTitles={memoryTitles}
            approvalCallIds={approvalCallIds}
            expiredApprovals={expiredApprovals}
            onForkEntry={handleForkEntry}
            forkingEntryId={forkingEntryId}
            forkDisabled={archived || isStreaming || forkingEntryId !== null}
            selectedTraceId={pinnedId}
            onSelectTrace={handleSelectTrace}
            onOpenCitation={handleOpenCitation}
            onOpenResource={handleOpenResource}
            highlightedEntryId={highlightedEntryId}
            compactionRunStatuses={compactionRunStatuses}
            expandedCompactions={expandedCompactions}
            onCompactionExpandedChange={setCompactionExpanded}
          />
          {liveTail}
        </div>
      </>
    );
  };

  const composer = () => {
    if (invalidId) {
      return null;
    }
    if (archived) {
      return (
        <div className="chat-archived">
          <span className="chat-archived__mark" aria-hidden="true">
            <Icon name="archive" size={16} />
          </span>
          <div className="chat-archived__copy">
            <strong>{t("chat.page.archivedTitle")}</strong>
            <p>{t("chat.page.archivedDetail")}</p>
          </div>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => void restoreThread()}
            disabled={restoring}
          >
            {restoring ? t("chat.page.restoring") : t("chat.page.restore")}
          </Button>
        </div>
      );
    }

    return (
      <>
        {retryState.retryable ? (
          <RetryBar
            state={retryState}
            disabled={
              isStreaming ||
              creating ||
              (conversationId !== null && conversationQuery.isError)
            }
            onRetry={handleRetryRun}
          />
        ) : null}
        <ChatComposer
          composerRef={composerRef}
          value={draft}
          onChange={setDraft}
          onSubmit={(value) => void submit(value)}
          attachments={composerAttachments}
          onAddFiles={addFiles}
          onRemoveAttachment={removeAttachment}
          onOpenUploads={openUploadsFolder}
          pending={creating || isStreaming}
          streaming={isStreaming}
          disabled={
            creating ||
            waitingForApproval ||
            (conversationId !== null && conversationQuery.isError)
          }
          blockReason={waitingForApproval ? "approval" : null}
          onStop={stop}
          modelPicker={
            modelChoice.visible ? (
              <ModelPicker
                options={modelChoice.options}
                value={modelChoice.value}
                fallback={modelChoice.fallback}
                unavailableLabel={modelChoice.unavailableLabel}
                status={modelChoice.status}
                lockedReason={
                  creating || isStreaming || waitingForApproval ? "running" : null
                }
                saving={modelChoice.saving}
                onChange={modelChoice.change}
              />
            ) : null
          }
        />
      </>
    );
  };

  const bannerError = visibleBannerError(lastError, retryState);
  const liveMessage = liveAnnouncementKey(stream, outcome);

  const totalEntries = conversation?.entries_total ?? entries.length;

  const streamPanel = (
    <section
      id={CHAT_PANE_IDS.thread}
      className="panel chat-stream-panel"
      aria-label={t("chat.page.streamAria")}
    >
      <div
        className="chat-stream__scroll"
        ref={scrollRef}
        tabIndex={-1}
      >
        <div className="chat-stream__inner" ref={scrollContentRef}>
          {threadContent()}
          <StreamErrorBanner
            detail={bannerError}
            onDismiss={() => setLastError(null)}
          />
        </div>
      </div>

      <div className="chat-composer-dock">
        <JumpToLatest
          visible={!follow.stuck && conversationId !== null}
          hasNewActivity={follow.hasNewActivity}
          onJump={follow.scrollToLatest}
        />
        {composer()}
      </div>
      <StreamLiveRegion message={liveMessage} />
    </section>
  );

  const inspector = (
    <ChatInspector
      inspectorRef={inspectorRef}
      tab={inspectorTab}
      onTab={setInspectorTab}
      trace={trace}
      pinnedId={pinnedId}
      onFollow={handleFollow}
      previewTarget={previewTarget}
      onCollapse={collapseInspector}
      narrow={narrow}
    />
  );

  return (
    <WebSourcesContext value={webSources}>
    <ChatArchivedContext value={archived}>
    <div className="chat-page">
      <ChatHeader
        conversation={conversation}
        conversationId={conversationId}
        transcript={transcript}
        archived={archived}
        drawerOpen={drawerOpen}
        status={{
          streaming: isStreaming,
          entries: totalEntries,
          awaitingApprovals: pendingApprovals.length,
        }}
        inspectorOpen={inspectorOpen}
        onToggleDrawer={toggleDrawer}
        onToggleInspector={toggleInspector}
        onNew={startNewConversation}
        onRename={renameConversation}
        schedule={headerSchedule}
        modelInUse={modelChoice.inUse}
        contextActions={
          <ContextActions
            key={`${conversationId ?? "new"}:${archived ? "archived" : "active"}`}
            conversationId={conversationId}
            streaming={isStreaming}
            compacting={stream?.purpose === "compaction"}
            onCompact={handleCompact}
            archived={archived}
            disabled={
              conversationId !== null &&
              (conversationLoading ||
                conversationQuery.isError ||
                waitingForApproval)
            }
          />
        }
      />

      <div className="chat-workspace">
        <ConversationRail
          conversations={conversationsQuery.data?.resources ?? []}
          loading={conversationsQuery.isLoading}
          error={conversationsQuery.error}
          activeId={conversationId}
          open={drawerOpen}
          overlay={narrow}
          onRetry={retryConversations}
          onNew={startNewConversation}
          onClose={closeDrawer}
          onNavigate={handleNavigate}
        />

        <div className="chat-split" ref={containerRef} data-pane={pane}>
          {streamPanel}

          {!narrow ? (
            <div
              className={[
                "chat-resizer",
                dragging ? "is-dragging" : null,
                collapsed ? "is-collapsed" : null,
              ]
                .filter(Boolean)
                .join(" ")}
              role="separator"
              aria-orientation="vertical"
              aria-label={t("chat.page.resizerAria")}
              aria-valuemin={0}
              aria-valuemax={Math.round(maxWidth)}
              aria-valuenow={Math.round(currentWidth)}
              aria-valuetext={
                collapsed
                  ? t("chat.page.resizerCollapsed")
                  : t("chat.page.resizerWidth", {
                      width: formatNumber(Math.round(currentWidth)),
                    })
              }
              aria-controls="chat-inspector"
              tabIndex={0}
              onPointerDown={handlePointerDown}
              onPointerMove={handlePointerMove}
              onPointerUp={handlePointerUp}
              onPointerCancel={handlePointerCancel}
              onKeyDown={handleKeyDown}
              title={
                collapsed
                  ? t("chat.page.resizerOpen")
                  : t("chat.page.resizerResize")
              }
            >
              <span className="chat-resizer__line" aria-hidden="true" />
            </div>
          ) : null}

          {narrow && pane === "inspector" ? (
            <button
              type="button"
              className="chat-scrim chat-inspector-scrim"
              onClick={collapseInspector}
              aria-label={t("chat.inspector.close")}
              tabIndex={-1}
            />
          ) : null}

          {shouldMountInspector(
            narrow,
            collapsed,
            pane,
            previewTarget !== null,
          ) ? (
            <div
              id="chat-inspector"
              className="chat-inspector-slot"
              style={{
                flexBasis: `var(${SPLIT_BASIS_VAR}, ${ratio * 100}%)`,
              }}
            >
              {inspector}
            </div>
          ) : null}
        </div>
      </div>
      <ResourcePreviewDialog
        resource={previewResource}
        onClose={() => setPreviewResource(null)}
      />
      <LeaveRunDialog
        open={blocker.state === "blocked"}
        onStay={stayOnRun}
        onLeave={leaveRun}
      />
      <ChatCompanion stream={stream} draft={draft} conversationKey={String(conversationId ?? "new")} />
    </div>
    </ChatArchivedContext>
    </WebSourcesContext>
  );
}
