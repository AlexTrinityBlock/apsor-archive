import { lazy, Suspense } from "react";
import { Navigate, useLocation } from "react-router-dom";

import "./library.css";
import "../viewer/viewer.css";

import {
  MEMORIES_HOME_URL,
  legacyLibraryRedirect,
  legacyNewMemoryRedirect,
  parseLibraryMemoryUrl,
  parseLibrarySharedUrl,
  parseLibraryUrl,
} from "../../lib/library-url";
import { LibraryBrowser } from "./LibraryBrowser";
import { LibrarySharedWorkspace } from "./shared/LibrarySharedWorkspace";
import { RouteFallback } from "../component/RouteFallback";

const LibraryMemoryWorkspace = lazy(() =>
  import("./memory/LibraryMemoryWorkspace").then((module) => ({
    default: module.LibraryMemoryWorkspace,
  })),
);

/**
 * Canonical entry point. Old query-string Library links, retired Media
 * gallery URLs, the retired Memories tab, and the retired new-memory page are
 * redirected before the browser state hooks mount, so saved citations and
 * history entries keep working.
 *
 * Files and Shared with me are the Library's two tabs and share one page
 * chrome. Shared with me is imported eagerly: a lazy chunk would swap the
 * whole page, header included, for a loading fallback on every tab switch.
 */
export function LibraryPage() {
  const location = useLocation();
  const legacy = legacyLibraryRedirect(location.pathname, location.search);
  if (legacy) {
    return <Navigate to={legacy.to} state={legacy.state} replace />;
  }
  const memoryRoute = parseLibraryMemoryUrl(location.pathname);
  if (memoryRoute?.kind === "new") {
    // The new-memory page became the Timeline's Write memory dialog.
    return <Navigate to={legacyNewMemoryRedirect(location.search)} replace />;
  }
  if (memoryRoute?.kind === "index") {
    // Memories are browsed on the Timeline; the Library has no Memories tab.
    return <Navigate to={MEMORIES_HOME_URL} replace />;
  }
  if (memoryRoute !== null) {
    return (
      <Suspense fallback={<RouteFallback />}>
        <LibraryMemoryWorkspace route={memoryRoute} />
      </Suspense>
    );
  }
  const sharedRoute = parseLibrarySharedUrl(location.pathname);
  if (sharedRoute !== null) {
    return <LibrarySharedWorkspace route={sharedRoute} />;
  }
  const route = parseLibraryUrl(location.pathname);
  if (route === null) {
    return <Navigate to="/library" replace />;
  }
  return <LibraryBrowser route={route} />;
}
