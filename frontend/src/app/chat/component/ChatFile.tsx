import { useState, type CSSProperties } from "react";
import { Link } from "react-router-dom";

import { libraryFileUrl } from "../../../lib/library-url";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { fileContentUrl } from "../../viewer/component/viewer-utils";
import { fileTypeLabel, formatAttachmentBytes } from "../attachments";
import { fileRefText } from "../file-ref";
import type { ChatFileView } from "../types";

const MAX_EDGE = 240;
const IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);

/**
 * Reserve the rendered box before the image loads: the known pixel size is
 * scaled into the 240px frame so the transcript does not jump on load.
 */
function reservedStyle(
  width: number | null,
  height: number | null,
): CSSProperties | undefined {
  if (width === null || height === null || width <= 0 || height <= 0) {
    return undefined;
  }
  const scale = Math.min(1, MAX_EDGE / width, MAX_EDGE / height);
  return {
    width: `min(${Math.round(width * scale)}px, 100%)`,
    aspectRatio: `${width} / ${height}`,
  };
}

interface ChatFileProps {
  readonly file: ChatFileView;
}

/**
 * One file sent with a message. It links to the file in the Library by id;
 * an image shows its picture. An image that cannot load (still being indexed,
 * or deleted since) or any other file shows a chip with its name and type; the
 * transcript does not know whether a file still exists, so the Library answers
 * that. A retired chat image that was never moved is a plain note.
 */
export function ChatFile({ file }: ChatFileProps) {
  const { t } = useI18n();
  const [imageFailed, setImageFailed] = useState(false);

  if (file.fileId === null) {
    return (
      <span className="chat-file chat-file--missing" title={file.fileName}>
        <Icon name="image" size={16} />
        <span className="chat-file__name">{file.fileName}</span>
        <span className="chat-file__meta">{t("chat.attachments.unavailable")}</span>
      </span>
    );
  }

  const href = libraryFileUrl(file.fileId);
  const label = t("chat.attachments.openAria", {
    name: file.fileName,
    ref: fileRefText(file.fileId),
  });
  if (IMAGE_TYPES.has(file.mimeType) && !imageFailed) {
    return (
      <Link className="chat-image" to={href} title={file.fileName} aria-label={label}>
        <img
          src={fileContentUrl(file.fileId)}
          alt={file.fileName}
          width={file.width ?? undefined}
          height={file.height ?? undefined}
          style={reservedStyle(file.width, file.height)}
          loading="lazy"
          decoding="async"
          onError={() => setImageFailed(true)}
        />
      </Link>
    );
  }

  return (
    <Link className="chat-file" to={href} title={file.fileName} aria-label={label}>
      <Icon name={IMAGE_TYPES.has(file.mimeType) ? "image" : "file"} size={16} />
      <span className="chat-file__name">{file.fileName}</span>
      <span className="chat-file__meta">
        {fileTypeLabel(file.fileName)}
        {file.sizeBytes > 0 ? ` · ${formatAttachmentBytes(file.sizeBytes)}` : null}
      </span>
    </Link>
  );
}
