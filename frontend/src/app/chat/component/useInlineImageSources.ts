import { useEffect, useState } from "react";

import type { InlineImage } from "../google-approval";

function readAsDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") resolve(reader.result);
      else reject(new Error("unreadable image"));
    };
    reader.onerror = () => reject(reader.error ?? new Error("unreadable image"));
    reader.readAsDataURL(blob);
  });
}

async function loadSource(url: string, signal: AbortSignal): Promise<string | null> {
  try {
    const response = await fetch(url, { credentials: "same-origin", signal });
    if (!response.ok) return null;
    const blob = await response.blob();
    return blob.type.startsWith("image/") ? await readAsDataUrl(blob) : null;
  } catch {
    return null;
  }
}

/**
 * The card's own previews of the pictures an HTML mail embeds, loaded as
 * `data:` URLs and keyed by placeholder, so the sandboxed preview frame (which
 * fetches nothing) can show them in place. `null` until every picture has
 * either loaded or failed; a failed one is simply missing from the map.
 */
export function useInlineImageSources(
  images: readonly InlineImage[],
): ReadonlyMap<string, string> | null {
  const wanted = images.flatMap((image) =>
    image.placeholder && image.previewUrl ? [[image.placeholder, image.previewUrl] as const] : [],
  );
  const key = JSON.stringify(wanted);
  const [loaded, setLoaded] = useState<{ key: string; sources: ReadonlyMap<string, string> } | null>(
    null,
  );

  useEffect(() => {
    const pairs = JSON.parse(key) as [string, string][];
    if (pairs.length === 0) return;
    const controller = new AbortController();
    void Promise.all(
      pairs.map(async ([placeholder, url]) => [placeholder, await loadSource(url, controller.signal)] as const),
    ).then((results) => {
      if (controller.signal.aborted) return;
      const sources = new Map<string, string>();
      for (const [placeholder, source] of results) if (source) sources.set(placeholder, source);
      setLoaded({ key, sources });
    });
    return () => controller.abort();
  }, [key]);

  if (wanted.length === 0) return new Map();
  return loaded?.key === key ? loaded.sources : null;
}
