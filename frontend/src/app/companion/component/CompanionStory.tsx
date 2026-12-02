import { useId, useState } from "react";

import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useToast } from "../../component/Toast";
import { useI18n } from "../../i18n";
import { companionRef, useCompanionStory, type CompanionStory as Story } from "../api";
import type { CompanionCharacter } from "../manifest";
import { PERSONA_MAX } from "../story";

function PersonaEditor({
  story,
  isPreset,
  initial,
}: {
  readonly story: Story;
  readonly isPreset: boolean;
  readonly initial: string;
}) {
  const { t, formatNumber } = useI18n();
  const toast = useToast();
  const fieldId = useId();
  const [draft, setDraft] = useState(initial);
  const [busy, setBusy] = useState(false);

  const run = async (action: () => Promise<void>, done: string) => {
    setBusy(true);
    try {
      await action();
      toast.success(done);
    } catch {
      toast.error(t("companion.story.error"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="companion-story__persona">
      <label className="companion-story__label" htmlFor={fieldId}>
        {t("companion.story.personaLabel")}
      </label>
      <textarea
        id={fieldId}
        className="input companion-story__persona-text"
        value={draft}
        rows={7}
        maxLength={PERSONA_MAX}
        aria-describedby={`${fieldId}-hint ${fieldId}-count`}
        onChange={(event) => setDraft(event.currentTarget.value)}
      />
      <div className="companion-story__persona-meta">
        <span id={`${fieldId}-hint`}>{t("companion.story.personaHint")}</span>
        <span id={`${fieldId}-count`} className="companion-story__count">
          {t("companion.story.personaCount", {
            count: formatNumber(draft.length),
            max: formatNumber(PERSONA_MAX),
          })}
        </span>
      </div>
      <div className="companion-story__actions">
        {isPreset ? (
          <Button
            variant="ghost"
            size="sm"
            disabled={!story.supported || busy}
            onClick={() => void run(story.resetPersona, t("companion.story.personaResetDone"))}
          >
            {t("companion.story.personaReset")}
          </Button>
        ) : null}
        <Button
          variant="ink"
          size="sm"
          disabled={!story.supported || busy || draft === initial}
          aria-busy={busy}
          onClick={() => void run(() => story.savePersona(draft), t("companion.story.personaSaved"))}
        >
          {t("companion.story.personaSave")}
        </Button>
      </div>
    </div>
  );
}

/**
 * A companion's story: the persona the assistant follows when speaking as the
 * librarian.
 */
export function CompanionStory({ character }: { readonly character: CompanionCharacter }) {
  const { t } = useI18n();
  const headingId = useId();
  const ref = companionRef(character);
  const story = useCompanionStory(ref);
  const isPreset = ref.startsWith("preset:");

  return (
    <section className="companion-story" aria-labelledby={headingId}>
      <header className="companion-story__head">
        <h3 id={headingId} className="companion-story__title">
          {t("companion.story.title", { name: character.name })}
        </h3>
        <p className="companion-story__description">
          {t("companion.story.description", { name: character.name })}
        </p>
        {!story.supported ? (
          <p className="companion-editor__notice" role="note">
            <Icon name="info" size={14} />
            <span>{t("companion.story.unavailable")}</span>
          </p>
        ) : null}
      </header>

      <PersonaEditor
        key={`${ref}:${story.persona?.text ?? ""}`}
        story={story}
        isPreset={isPreset}
        initial={story.persona?.text ?? ""}
      />
    </section>
  );
}
