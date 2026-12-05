import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { Loader } from "../../component/Loader";
import { Panel } from "../../component/Panel";
import { SwitchField } from "../../component/SwitchField";
import { useToast } from "../../component/Toast";
import {
  getGetLibrarianAccessQueryKey,
  updateLibrarianAccess,
  useGetLibrarianAccess,
} from "../../generated-apis-types/agent/agent";
import type { LibrarianAccessSchema } from "../../generated-apis-types/schemas";
import { useI18n, type TranslationKey } from "../../i18n";
import { apiErrorMessage } from "./settings-utils";

type AccessKey = keyof LibrarianAccessSchema;

/** The three switches in the owner's order: write, move, delete. */
const SWITCHES: readonly {
  readonly key: AccessKey;
  readonly label: TranslationKey;
  readonly hint: TranslationKey;
}[] = [
  {
    key: "ask_before_write",
    label: "settings.librarianAccess.write.label",
    hint: "settings.librarianAccess.write.hint",
  },
  {
    key: "ask_before_move",
    label: "settings.librarianAccess.move.label",
    hint: "settings.librarianAccess.move.hint",
  },
  {
    key: "ask_before_trash",
    label: "settings.librarianAccess.delete.label",
    hint: "settings.librarianAccess.delete.hint",
  },
];

/**
 * Librarian access: the account's own "ask before" switches for the
 * librarian's library changes. Off means automatic; on means the change
 * waits for the person's approval in the chat. Personal and owner-only on
 * the server.
 *
 * A switch flips at once (optimistic). Saves run one at a time, and each
 * sends the latest values of all three switches, so quick toggles never
 * undo each other. A failed save reverts only the switch it was for.
 */
export function LibrarianAccessPanel() {
  const { t } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const query = useGetLibrarianAccess();
  // The person's latest choices; null until they first toggle.
  const [local, setLocal] = useState<LibrarianAccessSchema | null>(null);
  const latest = useRef<LibrarianAccessSchema | null>(null);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const [pending, setPending] = useState<ReadonlySet<AccessKey>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const values = local ?? query.data ?? null;

  const markPending = (key: AccessKey, on: boolean) => {
    setPending((current) => {
      const next = new Set(current);
      if (on) {
        next.add(key);
      } else {
        next.delete(key);
      }
      return next;
    });
  };

  const save = async (key: AccessKey, checked: boolean) => {
    try {
      // The latest values at send time, not the ones seen at the click.
      const payload = latest.current;
      if (payload === null) {
        return;
      }
      const saved = await updateLibrarianAccess(payload);
      queryClient.setQueryData(getGetLibrarianAccessQueryKey(), saved);
      toast.success(t("settings.librarianAccess.savedToast"));
    } catch (caught) {
      // Revert only this switch; later choices for the others stay.
      if (latest.current !== null) {
        const reverted = { ...latest.current, [key]: !checked };
        latest.current = reverted;
        setLocal(reverted);
      }
      const message = apiErrorMessage(caught);
      setError(message);
      toast.error(message);
    } finally {
      markPending(key, false);
    }
  };

  const toggle = (key: AccessKey, checked: boolean) => {
    const base = latest.current ?? values;
    if (base === null) {
      return;
    }
    const next = { ...base, [key]: checked };
    latest.current = next;
    setLocal(next);
    setError(null);
    markPending(key, true);
    queue.current = queue.current.then(() => save(key, checked));
  };

  let body;
  if (query.isPending) {
    body = <Loader label={t("settings.librarianAccess.loading")} />;
  } else if (values === null) {
    body = (
      <div className="librarian-access__error" role="alert">
        <p>
          <Icon name="info" size={14} />
          {t("settings.librarianAccess.loadError")}
        </p>
        <Button variant="secondary" size="sm" onClick={() => void query.refetch()}>
          {t("core.common.retry")}
        </Button>
      </div>
    );
  } else {
    body = (
      <div className="librarian-access__switches">
        {SWITCHES.map((item) => (
          <SwitchField
            key={item.key}
            label={t(item.label)}
            hint={t(item.hint)}
            checked={values[item.key]}
            disabled={pending.has(item.key)}
            onChange={(checked) => toggle(item.key, checked)}
          />
        ))}
      </div>
    );
  }

  return (
    <Panel eyebrow={t("settings.librarianAccess.eyebrow")} title={t("settings.librarianAccess.title")}>
      <div className="librarian-access" aria-busy={pending.size > 0 || undefined}>
        <p className="librarian-access__intro">{t("settings.librarianAccess.intro")}</p>
        {body}
        {error ? (
          <p className="field-error" role="alert">
            {error}
          </p>
        ) : null}
        <p className="librarian-access__note">{t("settings.librarianAccess.note")}</p>
      </div>
    </Panel>
  );
}
