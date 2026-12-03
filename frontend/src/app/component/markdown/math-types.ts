import type { Options } from "react-markdown";

export type PluggableList = NonNullable<Options["remarkPlugins"]>;
export type Pluggable = PluggableList[number];

/** The remark/rehype pair that renders math once KaTeX has loaded. */
export interface MathPlugins {
  readonly remark: Pluggable;
  readonly rehype: Pluggable;
}
