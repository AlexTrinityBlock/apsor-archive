import { lazy, Suspense, useEffect } from "react";
import { Navigate, useLocation, useParams } from "react-router-dom";
import { createBrowserRouter } from "react-router-dom";

import {
  legacyMemoryRedirect,
  libraryFileUrl,
  MEMORIES_HOME_URL,
  libraryMemoryUrl,
} from "../lib/library-url";
import { AuthGate } from "./auth/AuthGate";
import { RequireRoot } from "./auth/RequireRoot";
import { RESUMED_ROUTE_STATE } from "./chat/missing-conversation";
import {
  clearLastChatConversation,
  readLastChatConversation,
} from "./chat/session-storage";
import { AppShell } from "./component/AppShell";
import { RouteError } from "./component/RouteError";
import { RouteFallback } from "./component/RouteFallback";
import { NotFoundPage } from "./not-found/page";
import { readPageNumber } from "./viewer/component/page-target";

const DashboardPage = lazy(() =>
  import("./dashboard/page").then((module) => ({ default: module.DashboardPage })),
);
const SearchPage = lazy(() =>
  import("./search/page").then((module) => ({ default: module.SearchPage })),
);
const TimelinePage = lazy(() =>
  import("./timeline/page").then((module) => ({ default: module.TimelinePage })),
);
const LibraryPage = lazy(() =>
  import("./library/page").then((module) => ({ default: module.LibraryPage })),
);
const TrashPage = lazy(() =>
  import("./trash/page").then((module) => ({ default: module.TrashPage })),
);
const TrashEntryPage = lazy(() =>
  import("./trash/EntryPage").then((module) => ({ default: module.TrashEntryPage })),
);
const McpLibraryPage = lazy(() =>
  import("./mcp/page").then((module) => ({ default: module.McpLibraryPage })),
);
const McpServerPage = lazy(() =>
  import("./mcp/ServerPage").then((module) => ({ default: module.McpServerPage })),
);
const SchedulesPage = lazy(() =>
  import("./schedules/page").then((module) => ({ default: module.SchedulesPage })),
);
const SchedulePage = lazy(() =>
  import("./schedules/SchedulePage").then((module) => ({ default: module.SchedulePage })),
);
const ConnectorsPage = lazy(() =>
  import("./connectors/page").then((module) => ({ default: module.ConnectorsPage })),
);
const ChatPage = lazy(() =>
  import("./chat/page").then((module) => ({ default: module.ChatPage })),
);
const QuestionsPage = lazy(() =>
  import("./questions/page").then((module) => ({ default: module.QuestionsPage })),
);
const AboutPage = lazy(() =>
  import("./about/page").then((module) => ({ default: module.AboutPage })),
);
const SettingsPage = lazy(() =>
  import("./settings/page").then((module) => ({ default: module.SettingsPage })),
);
const CompanionPage = lazy(() =>
  import("./companions/page").then((module) => ({ default: module.CompanionPage })),
);
const ProfilePage = lazy(() =>
  import("./profile/page").then((module) => ({ default: module.ProfilePage })),
);
const AccountsPage = lazy(() =>
  import("./accounts/page").then((module) => ({
    default: module.AccountsPage,
  })),
);
const AccountDetailPage = lazy(() =>
  import("./accounts/AccountDetailPage").then((module) => ({
    default: module.AccountDetailPage,
  })),
);
const CompanionWorldPage = lazy(() =>
  import("./companion-admin/page").then((module) => ({
    default: module.CompanionWorldPage,
  })),
);
const StorageCleanupPage = lazy(() =>
  import("./storage-cleanup/page").then((module) => ({
    default: module.StorageCleanupPage,
  })),
);
const ChangePasswordPage = lazy(() =>
  import("./auth/ChangePasswordPage").then((module) => ({
    default: module.ChangePasswordPage,
  })),
);

/** Keeps the old query string when a removed workspace redirects to its home. */
function RedirectWithQuery({ to }: { readonly to: string }) {
  const location = useLocation();
  const [pathname, search = ""] = to.split("?");
  const params = new URLSearchParams(search);
  for (const [key, value] of new URLSearchParams(location.search)) {
    if (!params.has(key)) {
      params.set(key, value);
    }
  }
  const query = params.toString();
  return <Navigate to={query ? `${pathname}?${query}` : pathname} replace />;
}

/** Ask is no longer a workspace; Chat is the only inquiry surface. */
function AskRedirect() {
  return <Navigate to="/chat" replace />;
}

/** A draft arriving at `/chat` always starts a new conversation. */
function hasRouteDraft(state: unknown): boolean {
  if (typeof state !== "object" || state === null) {
    return false;
  }
  const draft = (state as { draft?: unknown }).draft;
  return typeof draft === "string" && draft.trim().length > 0;
}

/**
 * Resumes the last conversation, except when a route draft is pending.
 * The clear happens in an effect so render stays free of storage writes.
 */
function ChatEntry() {
  const location = useLocation();
  const draftPending = hasRouteDraft(location.state);

  useEffect(() => {
    if (draftPending) {
      clearLastChatConversation();
    }
  }, [draftPending]);

  if (!draftPending) {
    const saved = readLastChatConversation();
    if (saved !== null) {
      // The flag lets a missing saved conversation start a new one quietly
      // instead of showing the not-found state an explicit link gets.
      return (
        <Navigate to={`/chat/${saved}`} replace state={RESUMED_ROUTE_STATE} />
      );
    }
  }

  return <ChatPage />;
}

function viewerFileTarget(fileId: string | undefined): number | null {
  if (!fileId || !/^\d+$/.test(fileId)) {
    return null;
  }
  const parsed = Number(fileId);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

function ViewerFileRedirect() {
  const { fileId } = useParams<{ fileId: string }>();
  const location = useLocation();
  const id = viewerFileTarget(fileId);
  if (id === null) {
    return <Navigate to="/library" replace />;
  }
  const params = new URLSearchParams(location.search);
  return (
    <Navigate
      to={libraryFileUrl(id, "files", {
        chunk: params.get("chunk"),
        page: readPageNumber(params.get("page")),
        mode: params.get("mode"),
      })}
      replace
    />
  );
}

function ViewerMemoryRedirect() {
  const { memoryId } = useParams<{ memoryId: string }>();
  return <Navigate to={libraryMemoryUrl(memoryId ?? "")} replace />;
}

/** Memory moved into the Library; keep `/memory/...` deep links and state. */
function LegacyMemoryRedirect() {
  const location = useLocation();
  const to =
    legacyMemoryRedirect(location.pathname, location.search) ??
    MEMORIES_HOME_URL;
  return <Navigate to={to} state={location.state} replace />;
}

/** The Media gallery was folded into Files; old media links open the file. */
function ViewerMediaRedirect() {
  const { mediaId } = useParams<{ mediaId: string }>();
  const location = useLocation();
  const id = viewerFileTarget(mediaId);
  if (id === null) {
    return <Navigate to="/library" replace />;
  }
  const params = new URLSearchParams(location.search);
  return (
    <Navigate
      to={libraryFileUrl(id, "files", {
        chunk: params.get("chunk"),
        page: readPageNumber(params.get("page")),
        mode: params.get("mode"),
      })}
      replace
    />
  );
}

export const router = createBrowserRouter([
  {
    path: "/",
    element: <AuthGate />,
    errorElement: <RouteError />,
    children: [
      // Redirect before mounting the shell so the layout never captures the
      // transient "/" location. Otherwise a mobile drawer opened right after
      // login compares against the stale path and never opens.
      { index: true, element: <Navigate to="/chat" replace /> },
      {
        element: <AppShell />,
        children: [
          { path: "dashboard", element: <DashboardPage /> },
          { path: "overview", element: <Navigate to="/dashboard" replace /> },
          // Sign-in is rendered by AuthGate on any path; these common URLs
          // land on the archive home once the session exists.
          { path: "login", element: <Navigate to="/" replace /> },
          { path: "signin", element: <Navigate to="/" replace /> },
          { path: "search", element: <SearchPage /> },
          { path: "timeline", element: <TimelinePage /> },
          { path: "library/*", element: <LibraryPage /> },
          { path: "trash", element: <TrashPage /> },
          { path: "trash/e/:entryId", element: <TrashEntryPage /> },
          { path: "mcp", element: <McpLibraryPage /> },
          { path: "mcp/:serverId", element: <McpServerPage /> },
          { path: "tree", element: <Navigate to="/library" replace /> },
          { path: "media", element: <RedirectWithQuery to="/library" /> },
          { path: "memory", element: <LegacyMemoryRedirect /> },
          { path: "memory/*", element: <LegacyMemoryRedirect /> },
          { path: "chat", element: <ChatEntry /> },
          { path: "chat/:conversationId", element: <ChatPage /> },
          { path: "schedules", element: <SchedulesPage /> },
          { path: "schedules/:scheduleId", element: <SchedulePage /> },
          { path: "questions", element: <QuestionsPage /> },
          { path: "ask", element: <AskRedirect /> },
          { path: "about", element: <AboutPage /> },
          { path: "method", element: <Navigate to="/about" replace /> },
          { path: "docs", element: <Navigate to="/about" replace /> },
          { path: "settings", element: <SettingsPage /> },
          { path: "connectors", element: <ConnectorsPage /> },
          { path: "profile", element: <ProfilePage /> },
          { path: "companion", element: <CompanionPage /> },
          { path: "change-password", element: <ChangePasswordPage /> },
          {
            path: "accounts",
            element: (
              <RequireRoot>
                <AccountsPage />
              </RequireRoot>
            ),
          },
          {
            path: "companion-world",
            element: (
              <RequireRoot>
                <CompanionWorldPage />
              </RequireRoot>
            ),
          },
          {
            path: "accounts/world",
            element: <RedirectWithQuery to="/companion-world" />,
          },
          {
            path: "storage-cleanup",
            element: (
              <RequireRoot>
                <StorageCleanupPage />
              </RequireRoot>
            ),
          },
          {
            path: "accounts/:userId",
            element: (
              <RequireRoot>
                <AccountDetailPage />
              </RequireRoot>
            ),
          },
          { path: "viewer/file/:fileId", element: <ViewerFileRedirect /> },
          { path: "viewer/media/:mediaId", element: <ViewerMediaRedirect /> },
          { path: "viewer/memory/:memoryId", element: <ViewerMemoryRedirect /> },
          {
            path: "*",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <NotFoundPage />
              </Suspense>
            ),
          },
        ],
      },
    ],
  },
]);
