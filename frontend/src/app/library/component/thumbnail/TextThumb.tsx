import { Icon } from "../../../component/Icon";
import {
  ExcerptContinues,
  LightMarkdown,
  PlainTextLines,
} from "../../../component/LightMarkdown";
import {
  getGetFilePreviewTextQueryKey,
  useGetFilePreviewText,
} from "../../../generated-apis-types/files/files";
import type { PathFileSchema } from "../../../generated-apis-types/schemas";
import { textThumbState } from "./text-thumb";

/** A few grey bars where the excerpt will appear; no spinner, no image. */
function TextSkeleton() {
  return (
    <span className="library-text-thumb library-text-thumb--skeleton">
      <span className="library-text-thumb__bar library-text-thumb__bar--title" />
      <span className="library-text-thumb__bar" />
      <span className="library-text-thumb__bar" />
      <span className="library-text-thumb__bar library-text-thumb__bar--short" />
      <span className="library-text-thumb__bar" />
    </span>
  );
}

/**
 * The File Library card for a Markdown or plain-text file: its excerpt as a
 * miniature page (Markdown lightly rendered by the shared renderer), never the
 * snapshot image. The excerpt is fetched only once the card is in view, and is
 * keyed by the file version so a replacement refetches.
 */
export function TextThumb({
  file,
  inView,
}: {
  readonly file: PathFileSchema;
  readonly inView: boolean;
}) {
  const query = useGetFilePreviewText(file.file_id, {
    query: {
      enabled: inView && file.has_original,
      staleTime: Infinity,
      retry: false,
      queryKey: [...getGetFilePreviewTextQueryKey(file.file_id), file.update_time],
    },
  });
  const state = textThumbState(file.raw_file_path, file.has_original, query);
  if (state.status === "unavailable") {
    return (
      <span className="library-thumb__tile">
        <Icon name="file" size={26} />
      </span>
    );
  }
  if (state.status === "loading") {
    return <TextSkeleton />;
  }
  return (
    <span className="library-text-thumb">
      {state.markdown ? <LightMarkdown text={state.text} /> : <PlainTextLines text={state.text} />}
      {state.truncated ? <ExcerptContinues /> : null}
    </span>
  );
}
