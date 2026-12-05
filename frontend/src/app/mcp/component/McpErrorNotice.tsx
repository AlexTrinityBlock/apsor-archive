import { useEffect, useRef } from "react";

import { ApiError } from "../../../apis/fetch-client";
import { useI18n, type Translate } from "../../i18n";
import { mcpErrorCopy } from "../mcp-rules";

/** One readable sentence for a failed MCP request (used in toasts). */
export function mcpErrorMessage(error: unknown, t: Translate): string {
  const code = error instanceof ApiError ? error.code : null;
  const copy = mcpErrorCopy(code);
  return `${t(copy.title)}. ${t(copy.hint)}`;
}

interface McpErrorNoticeProps {
  readonly code: string | null | undefined;
  readonly httpStatus?: number | null;
  readonly detail?: string | null;
  /** Move focus to the headline when the notice appears (test failures). */
  readonly focusOnMount?: boolean;
}

/**
 * A friendly failure: a headline and a hint for the stable code, with the
 * HTTP status, the code, and the server's own message behind a disclosure.
 * Headers and keys are never part of it.
 */
export function McpErrorNotice({
  code,
  httpStatus = null,
  detail = null,
  focusOnMount = false,
}: McpErrorNoticeProps) {
  const { t } = useI18n();
  const headline = useRef<HTMLHeadingElement>(null);
  const copy = mcpErrorCopy(code);

  useEffect(() => {
    if (focusOnMount) headline.current?.focus();
  }, [focusOnMount]);

  return (
    <div className="mcp-error" role="alert">
      <h3 className="mcp-error__title" ref={headline} tabIndex={-1}>
        <span className="mcp-dot mcp-dot--error" aria-hidden="true" />
        {t(copy.title)}
      </h3>
      <p className="mcp-error__hint">{t(copy.hint)}</p>
      {code || httpStatus || detail ? (
        <details className="mcp-disclosure">
          <summary>{t("mcp.dialog.technical")}</summary>
          <ul className="mcp-error__details">
            {httpStatus ? <li>{t("mcp.dialog.httpStatus", { status: httpStatus })}</li> : null}
            {code ? <li>{t("mcp.dialog.code", { code })}</li> : null}
            {detail ? <li className="mcp-error__detail">{detail}</li> : null}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
