import { Fragment, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { libraryFileUrl } from "../../../lib/library-url";
import { useI18n } from "../../i18n";
import { fileRefText } from "../file-ref";

/** A path exactly as stored: isolated direction, never translated, wraps anywhere. */
export function PathText({ path }: { readonly path: string }) {
  return (
    <bdi>
      <code className="chat-file-approval__path">{path}</code>
    </bdi>
  );
}

/** `file:<id>`, linked to the file by its id; shown before the file's path. */
export function FileRef({ fileId }: { readonly fileId: number }) {
  return (
    <>
      <Link to={libraryFileUrl(fileId)} className="chat-file-approval__id">
        <code>{fileRefText(fileId)}</code>
      </Link>{" "}
    </>
  );
}

const SLOT = "\u0000";

/**
 * A translated sentence with one placeholder rendered as a node (a path in
 * `<bdi><code>`), so the path is never part of the translated string.
 */
export function WithSlot({
  text,
  slot,
}: {
  readonly text: (placeholder: string) => string;
  readonly slot: ReactNode;
}) {
  const parts = text(SLOT).split(SLOT);
  return (
    <>
      {parts.map((part, index) => (
        // The template's own order is the identity of each part.
        <Fragment key={index}>
          {index > 0 ? slot : null}
          {part}
        </Fragment>
      ))}
    </>
  );
}

/** Paths as `a, b, c +N more`; `total` is the server's full count. */
export function PathList({
  paths,
  total,
  visible,
}: {
  readonly paths: readonly string[];
  readonly total: number;
  readonly visible: number;
}) {
  const { t, formatNumber } = useI18n();
  const shown = paths.slice(0, visible);
  const hidden = Math.max(0, total - shown.length);
  return (
    <>
      {shown.map((path, index) => (
        <Fragment key={path}>
          {index > 0 ? ", " : null}
          <PathText path={path} />
        </Fragment>
      ))}
      {hidden > 0 ? ` ${t("chat.moveStep.more", { count: formatNumber(hidden) })}` : null}
    </>
  );
}
