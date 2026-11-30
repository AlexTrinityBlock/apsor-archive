import { companionIdFromRef, selectCharacter, useCompanionCatalog } from "../../companion/api";
import { WorkIcon } from "../../component/WorkModeIcons";
import type { AgentSpeakerSchema } from "../../generated-apis-types/schemas";
import { useWorkMode } from "../../hook/useWorkMode";
import { useI18n } from "../../i18n";

interface SpeakerMarkProps {
  readonly speaker: AgentSpeakerSchema;
}

/**
 * The librarian who said an assistant step: a small portrait and her name.
 * Speakers can change mid-conversation when the person switches companion, so
 * every step shows who said it rather than the conversation's first companion.
 * In work mode the portrait becomes the grounded-answer line icon; the name
 * and tooltip stay.
 */
export function SpeakerMark({ speaker }: SpeakerMarkProps) {
  const catalog = useCompanionCatalog();
  const workMode = useWorkMode();
  const character = selectCharacter(catalog, companionIdFromRef(speaker.ref));
  return (
    <SpeakerMarkView
      name={speaker.name || character?.name || speaker.ref}
      portrait={character?.portrait ?? null}
      accent={character?.accent}
      workMode={workMode}
    />
  );
}

interface SpeakerMarkViewProps {
  readonly name: string;
  readonly portrait: string | null;
  readonly accent: string | undefined;
  readonly workMode: boolean;
}

/** Pure view of {@link SpeakerMark}, rendered directly by tests. */
export function SpeakerMarkView({ name, portrait, accent, workMode }: SpeakerMarkViewProps) {
  const { t } = useI18n();
  let mark = null;
  if (workMode) {
    mark = (
      <span className="chat-turn__speaker-icon" aria-hidden="true">
        <WorkIcon name="grounded-answer" size={12} />
      </span>
    );
  } else if (portrait) {
    mark = (
      <img
        className="chat-turn__speaker-portrait"
        src={portrait}
        alt=""
        width={17}
        height={17}
        decoding="async"
        style={{ borderColor: accent }}
      />
    );
  }
  return (
    <span className="chat-turn__speaker" title={t("chat.assistant.saidBy", { name })}>
      {mark}
      <span className="chat-turn__speaker-name">{name}</span>
    </span>
  );
}
