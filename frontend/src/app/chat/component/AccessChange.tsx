import { Icon } from "../../component/Icon";
import { useI18n, type TranslationKey } from "../../i18n";
import { WithSlot } from "./FilePathText";

/** Account names joined the locale's way ("A, B, and C" / "A、B 和 C"); names stay as written. */
function Names({ names }: { readonly names: readonly string[] }) {
  const { locale } = useI18n();
  const parts = new Intl.ListFormat(locale, {
    style: "long",
    type: "conjunction",
  }).formatToParts(names);
  return (
    <>
      {parts.map((part, index) =>
        part.type === "element" ? (
          // Display names are account content: isolated, never translated.
          <bdi key={index} className="chat-file-approval__account">
            {part.value}
          </bdi>
        ) : (
          <span key={index}>{part.value}</span>
        ),
      )}
    </>
  );
}

/**
 * Who gains or loses read access through a shared folder when files move.
 * Renders nothing when access does not change.
 */
export function AccessChange({
  gained,
  lost,
  gainedKey,
  lostKey,
}: {
  readonly gained: readonly string[];
  readonly lost: readonly string[];
  readonly gainedKey: TranslationKey;
  readonly lostKey: TranslationKey;
}) {
  const { t } = useI18n();
  if (gained.length === 0 && lost.length === 0) {
    return null;
  }
  return (
    <ul className="chat-file-approval__access">
      {gained.length > 0 ? (
        <li>
          <Icon name="users" size={13} />
          <WithSlot
            text={(slot) => t(gainedKey, { names: slot })}
            slot={<Names names={gained} />}
          />
        </li>
      ) : null}
      {lost.length > 0 ? (
        <li>
          <Icon name="users" size={13} />
          <WithSlot
            text={(slot) => t(lostKey, { names: slot })}
            slot={<Names names={lost} />}
          />
        </li>
      ) : null}
    </ul>
  );
}
