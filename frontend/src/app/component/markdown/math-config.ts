/**
 * The remark-math and rehype-katex configuration shared by every Markdown
 * renderer. Import it only through `math-plugins.ts`, which the lazy loader in
 * `useMarkdownMath` reaches, so KaTeX stays out of the main bundle.
 */
import rehypeKatex, { type Options as KatexOptions } from "rehype-katex";
import remarkMath, { type Options as RemarkMathOptions } from "remark-math";

import type { MathPlugins } from "./math-types";

// `normalizeMathDelimiters` already turned Pandoc-style `$…$` into `$$…$$`,
// so remark-math never has to guess whether a lone `$` is currency.
const REMARK_MATH_OPTIONS: RemarkMathOptions = { singleDollarTextMath: false };

// rehype-katex forces `throwOnError` itself and falls back to KaTeX's
// non-throwing error span, so a malformed or half-streamed formula renders
// its source instead of breaking the message.
const KATEX_OPTIONS: KatexOptions = {
  // No \href, \url, \includegraphics, \htmlClass, or other trusted commands.
  trust: false,
  // LaTeX-compatibility warnings are noise for archive notes and model prose.
  strict: "ignore",
  // Bound \rule / \kern sizes (em) and macro expansion to keep hostile input cheap.
  maxSize: 20,
  maxExpand: 1000,
  // Partial formulas show muted source instead of flashing red while streaming.
  errorColor: "var(--mono-l3)",
};

export const MATH_PLUGINS: MathPlugins = {
  remark: [remarkMath, REMARK_MATH_OPTIONS],
  rehype: [rehypeKatex, KATEX_OPTIONS],
};
