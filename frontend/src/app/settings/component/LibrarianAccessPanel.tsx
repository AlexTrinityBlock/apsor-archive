import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Panel } from "../../component/Panel";
import { QueryState } from "../../component/QueryState";
import { SwitchField } from "../../component/SwitchField";
import { useToast } from "../../component/Toast";
import {
  getGetLibrarianAccessQueryKey,
  useGetLibrarianAccess,
  useUpdateLibrarianAccess,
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
 * librarian's library changes. Each switch saves at once with the full
 * three-value payload; off means automatic, on means the change waits for
 * the person's approval in the chat. Personal and owner-only on the server.
 */
export function LibrarianAccessPanel() {
  const { t } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const query = useGetLibrarianAccess();
  const update = useUpdateLibrarianAccess();
  const [pendingKey, setPendingKey] = useState<AccessKey | null>(null);
  const [error, setError] = useState<string | null>(null);
  const current = query.data;

  const toggle = async (key: AccessKey, checked: boolean) => {
    if (!current) {
      return;
    }
    setError(null);
    setPendingKey(key);
    try {
      const saved = await update.mutateAsync({ data: { ...current, [key]: checked } });
      queryClient.setQueryData(getGetLibrarianAccessQueryKey(), saved);
      toast.success(t("settings.librarianAccess.savedToast"));
    } catch (caught) {
      // The switch shows the stored value again, since the query is unchanged.
      const message = apiErrorMessage(caught);
      setError(message);
      toast.error(message);
    } finally {
      setPendingKey(null);
    }
  };

  return (
    <Panel eyebrow={t("settings.librarianAccess.eyebrow")} title={t("settings.librarianAccess.title")}>
      <div className="librarian-access" aria-busy={pendingKey !== null || undefined}>
        <p className="librarian-access__intro">{t("settings.librarianAccess.intro")}</p>
        <QueryState
          loading={query.isPending}
          error={query.error}
          loadingLabel={t("settings.librarianAccess.loading")}
        >
          {current ? (
            <div className="librarian-access__switches">
              {SWITCHES.map((item) => (
                <SwitchField
                  key={item.key}
                  label={t(item.label)}
                  hint={t(item.hint)}
                  checked={current[item.key]}
                  disabled={pendingKey === item.key}
                  onChange={(checked) => void toggle(item.key, checked)}
                />
              ))}
            </div>
          ) : null}
        </QueryState>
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
