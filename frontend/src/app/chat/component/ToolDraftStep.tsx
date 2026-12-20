import { memo, useMemo, useRef } from "react";

import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import type { ChatStreamToolDraft } from "../hook/stream-reducer";
import { useFollowTail } from "../hook/useFollowTail";
import { readToolDraft } from "../tool-draft";
import { toolStepLabel } from "../tool-label";
import { CodeBlock } from "./CodeBlock";

/**
 * The program as it is written. Once it outgrows the block's height the
 * block keeps its own scroll at the newest line, unless the reader scrolled
 * up inside it.
 */
function DraftCode({ code, label }: { readonly code: string; readonly label: string }) {
  const codeRef = useRef<HTMLPreElement>(null);
  useFollowTail(codeRef, code);
  return <CodeBlock ref={codeRef} code={code} language="python" label={label} />;
}

/**
 * A tool call the model is still writing, in the place its step card will
 * take. A program shows its code growing in the same frame as the open
 * `run_code` card, so the real card replaces it without a jump; any other
 * tool shows only its label.
 */
export const ToolDraftStep = memo(function ToolDraftStep({
  draft,
}: {
  readonly draft: ChatStreamToolDraft;
}) {
  const { t } = useI18n();
  const view = useMemo(() => readToolDraft(draft), [draft]);
  if (view.kind === "label") {
    return (
      <p className="chat-tool-draft" aria-busy="true">
        <span className="chat-pulse" aria-hidden="true" />
        {view.name === null
          ? t("chat.tool.writingCall")
          : toolStepLabel(view.name, null, t)}
      </p>
    );
  }
  return (
    <article
      className="chat-result chat-tool-step chat-run-code is-draft"
      aria-busy="true"
    >
      <header className="chat-run-code__row">
        <span className="chat-run-code__toggle">
          <span className="chat-run-code__mark" aria-hidden="true">
            <span className="chat-pulse" />
          </span>
          <span className="chat-run-code__title">{t("chat.runCode.writing")}</span>
          <Icon
            name="chevron-down"
            size={12}
            className="chat-run-code__chevron is-open"
          />
        </span>
      </header>
      {view.code.length > 0 ? (
        <div className="chat-run-code__body">
          <section className="chat-run-code__section">
            <div className="chat-run-code__label-row">
              <p className="chat-run-code__label">{t("chat.runCode.code")}</p>
            </div>
            <DraftCode code={view.code} label={t("chat.runCode.code")} />
          </section>
        </div>
      ) : null}
    </article>
  );
});
