/**
 * The lazily loaded half of the shared Markdown math setup. This module is
 * only reached through the dynamic import in `useMarkdownMath`, so KaTeX, its
 * stylesheet, and its fonts are split into a chunk that loads the first time
 * a rendered document actually contains math. Fonts are bundled by Vite and
 * served same-origin; nothing is fetched from a CDN.
 */
import "katex/dist/katex.min.css";
import "./markdown-math.css";

export { MATH_PLUGINS } from "./math-config";
