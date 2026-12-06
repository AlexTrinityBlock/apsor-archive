/*
 * Papa Parse ships no type declarations, and `@types/papaparse` references
 * Node's types, which the browser tsconfig deliberately leaves out. This
 * declares only the synchronous string parse the viewer uses, with the config
 * and result fields documented at https://www.papaparse.com/docs.
 */
declare module "papaparse" {
  export interface ParseConfig {
    /** Empty or omitted: auto-detect from `delimitersToGuess`. */
    readonly delimiter?: string;
    readonly delimitersToGuess?: readonly string[];
    /** `"greedy"` also skips lines that hold only whitespace. */
    readonly skipEmptyLines?: boolean | "greedy";
  }

  export interface ParseError {
    readonly type: string;
    readonly code: string;
    readonly message: string;
    readonly row?: number;
  }

  export interface ParseMeta {
    readonly delimiter: string;
    readonly linebreak: string;
    readonly aborted: boolean;
    readonly truncated: boolean;
  }

  export interface ParseResult<T> {
    readonly data: T[];
    readonly errors: ParseError[];
    readonly meta: ParseMeta;
  }

  export function parse<T>(input: string, config?: ParseConfig): ParseResult<T>;

  const Papa: { readonly parse: typeof parse };
  export default Papa;
}
