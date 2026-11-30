import { lazy, Suspense } from "react";
import { Navigate, useLocation } from "react-router-dom";

import "./library.css";
import "../viewer/viewer.css";

import {
  legacyLibraryRedirect,
  legacyNewMemoryRedirect,
  parseLibraryMemoryUrl,
  parseLibrarySharedUrl,
  parseLibraryUrl,
} from "../../lib/library-url";
import { LibraryBrowser } from "./LibraryBrowser";
import { RouteFallback } from "../component/RouteFallback";

const LibraryMemoryWorkspace = lazy(() =>
  import("./memory/LibraryMemoryWorkspace").then((module) => ({
    default: module.LibraryMemoryWorkspace,
  })),
);

const LibrarySharedWorkspace = lazy(() =>
  import("./shared/LibrarySharedWorkspace").then((module) => ({
    default: module.LibrarySharedWorkspace,
  })),
);

/**
 * Canonical entry point. Old query-string Library links, retired Media
 * gallery URLs, and the retired new-memory page are redirected before the
 * browser state hooks mount, so saved citations and history entries keep
 * working.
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
  if (memoryRoute !== null) {
    return (
      <Suspense fallback={<RouteFallback />}>
        <LibraryMemoryWorkspace route={memoryRoute} />
      </Suspense>
    );
  }
  const sharedRoute = parseLibrarySharedUrl(location.pathname);
  if (sharedRoute !== null) {
    return (
      <Suspense fallback={<RouteFallback />}>
        <LibrarySharedWorkspace route={sharedRoute} />
      </Suspense>
    );
  }
  const route = parseLibraryUrl(location.pathname);
  if (route === null) {
    return <Navigate to="/library" replace />;
  }
  return <LibraryBrowser route={route} />;
}
