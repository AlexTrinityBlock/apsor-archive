import { useEffect, useMemo, useState } from "react";

import { hasMathSyntax, normalizeMathDelimiters } from "../../../lib/markdown-math";
import type { MathPlugins, PluggableList } from "./math-types";

let loadedPlugins: MathPlugins | null = null;
let pendingPlugins: Promise<MathPlugins> | null = null;

function loadMathPlugins(): Promise<MathPlugins> {
  pendingPlugins ??= import("./math-plugins").then(
    (module) => {
      loadedPlugins = module.MATH_PLUGINS;
      return module.MATH_PLUGINS;
    },
    (error: unknown) => {
      // Let a later render retry, for example after a redeploy.
      pendingPlugins = null;
      throw error;
    },
  );
  return pendingPlugins;
}

const NO_PLUGINS: PluggableList = [];

interface MarkdownMath {
  readonly markdown: string;
  readonly remarkPlugins: PluggableList;
  readonly rehypePlugins: PluggableList;
}

/**
 * Shared math setup for every `ReactMarkdown` renderer.
 *
 * The source is normalized (`$…$`, `\(…\)`, `\[…\]`) and, once it contains
 * math, KaTeX is loaded on demand. Until then, or when there is no math, the
 * original source renders with the caller's plugins unchanged. Pass a
 * module-level `remarkPlugins` array so the returned lists stay stable and
 * React Markdown does not rebuild its processor on every streamed token.
 */
export function useMarkdownMath(
  markdown: string,
  remarkPlugins: PluggableList,
): MarkdownMath {
  const normalized = useMemo(() => normalizeMathDelimiters(markdown), [markdown]);
  const wantsMath = hasMathSyntax(normalized);
  const [plugins, setPlugins] = useState<MathPlugins | null>(loadedPlugins);

  useEffect(() => {
    if (!wantsMath || plugins !== null) {
      return;
    }
    let active = true;
    loadMathPlugins().then(
      (loaded) => {
        if (active) {
          setPlugins(loaded);
        }
      },
      () => {
        // The math stays as source text; the rest of the document is unaffected.
      },
    );
    return () => {
      active = false;
    };
  }, [plugins, wantsMath]);

  const mathRemark = useMemo(
    () => (plugins === null ? remarkPlugins : [...remarkPlugins, plugins.remark]),
    [plugins, remarkPlugins],
  );
  const mathRehype = useMemo(
    () => (plugins === null ? NO_PLUGINS : [plugins.rehype]),
    [plugins],
  );

  if (plugins === null) {
    return { markdown, remarkPlugins, rehypePlugins: NO_PLUGINS };
  }
  return { markdown: normalized, remarkPlugins: mathRemark, rehypePlugins: mathRehype };
}
