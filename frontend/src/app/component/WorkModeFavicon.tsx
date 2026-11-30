import { useEffect } from "react";

import { useWorkMode } from "../hook/useWorkMode";
import { workFaviconHref } from "./WorkModeIcons";

const ORIGINAL_HREF = "workModeOriginalHref";
const ORIGINAL_TYPE = "workModeOriginalType";

/**
 * Swap the browser-tab icon (the librarian portrait) for the archive-core
 * line mark while work mode is on, and restore the original links when it is
 * turned off or the shell unmounts. Renders nothing.
 */
export function WorkModeFavicon() {
  const workMode = useWorkMode();
  useEffect(() => {
    if (!workMode) {
      return undefined;
    }
    const links = [...document.querySelectorAll<HTMLLinkElement>('link[rel~="icon"]')];
    const href = workFaviconHref();
    for (const link of links) {
      link.dataset[ORIGINAL_HREF] = link.getAttribute("href") ?? "";
      link.dataset[ORIGINAL_TYPE] = link.getAttribute("type") ?? "";
      link.type = "image/svg+xml";
      link.href = href;
    }
    return () => {
      for (const link of links) {
        const original = link.dataset[ORIGINAL_HREF];
        if (original === undefined) {
          continue;
        }
        link.setAttribute("href", original);
        const type = link.dataset[ORIGINAL_TYPE];
        if (type) {
          link.setAttribute("type", type);
        } else {
          link.removeAttribute("type");
        }
        delete link.dataset[ORIGINAL_HREF];
        delete link.dataset[ORIGINAL_TYPE];
      }
    };
  }, [workMode]);
  return null;
}
