import { useState, type FormEvent } from "react";

import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Loader } from "../../component/Loader";
import { MEMORY_CONTENT_LIMIT } from "../../component/memory/write-memory";
import { useToast } from "../../component/Toast";
import {
  useCreateCompanionStoryMemoryAdmin,
  useListCompanionPresetsAdmin,
  useListCompanionStoryMemoriesAdmin,
  useRetireCompanionStoryMemoryAdmin,
  useUpdateCompanionStoryMemoryAdmin,
} from "../../generated-apis-types";
import type {
  ListCompanionStoryMemoriesAdminParams,
  StoryMemoryAdminSchema,
} from "../../generated-apis-types/schemas";
import { useApiErrorMessage, useI18n } from "../../i18n";
import { useAdminRefresh } from "../hook/useAdminRefresh";

type Locale = "en" | "zh-TW" | "zh-CN";
const LOCALES: readonly Locale[] = ["en", "zh-TW", "zh-CN"];

/** Run one story-memory change: toast, then refresh every admin query. */
function useStoryRunner() {
  const toast = useToast();
  const apiErrorMessage = useApiErrorMessage();
  const refresh = useAdminRefresh();
  return async (action: () => Promise<unknown>, done: string): Promise<boolean> => {
    try {
      await action();
      refresh();
      toast.success(done);
      return true;
    } catch (caught) {
      toast.error(apiErrorMessage(caught, "companionAdmin.world.error"));
      return false;
    }
  };
}

function StoryMemoryForm({
  initialTitle,
  initialText,
  busy,
  submitLabel,
  onSubmit,
  onCancel,
}: {
  readonly initialTitle: string;
  readonly initialText: string;
  readonly busy: boolean;
  readonly submitLabel: string;
  readonly onSubmit: (title: string, text: string) => void;
  readonly onCancel: () => void;
}) {
  const { t, formatNumber } = useI18n();
  const [title, setTitle] = useState(initialTitle);
  const [text, setText] = useState(initialText);
  const [error, setError] = useState<string | null>(null);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (text.trim().length === 0) {
      setError(t("companionAdmin.storyMemories.textRequired"));
      return;
    }
    setError(null);
    onSubmit(title.trim(), text.trim());
  };
  return (
    <form className="ca-lore-form" onSubmit={submit}>
      <label className="ca-field">
        <span>{t("companionAdmin.storyMemories.titleLabel")}</span>
        <input
          className="input"
          value={title}
          maxLength={200}
          onChange={(event) => setTitle(event.target.value)}
          disabled={busy}
        />
        <small>{t("companionAdmin.storyMemories.titleHint")}</small>
      </label>
      <label className="ca-field">
        <span>{t("companionAdmin.storyMemories.textLabel")}</span>
        <textarea
          className="textarea"
          rows={6}
          value={text}
          maxLength={MEMORY_CONTENT_LIMIT}
          onChange={(event) => {
            setText(event.target.value);
            setError(null);
          }}
          disabled={busy}
        />
        <small>
          {t("companionAdmin.storyMemories.textHint", {
            count: formatNumber(text.length),
            max: formatNumber(MEMORY_CONTENT_LIMIT),
          })}
        </small>
      </label>
      {error ? (
        <p className="ca-hint" role="alert">
          {error}
        </p>
      ) : null}
      <div className="ca-row">
        <Button type="submit" size="sm" disabled={busy}>
          {submitLabel}
        </Button>
        <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={onCancel}>
          {t("companionAdmin.storyMemories.cancel")}
        </Button>
      </div>
    </form>
  );
}

function StoryMemoryItem({
  item,
  busy,
  onSave,
  onToggleRetired,
}: {
  readonly item: StoryMemoryAdminSchema;
  readonly busy: boolean;
  readonly onSave: (title: string, text: string) => Promise<boolean>;
  readonly onToggleRetired: () => void;
}) {
  const { t, formatDateTime } = useI18n();
  const [editing, setEditing] = useState(false);
  const retired = item.status === "deprecated";
  return (
    <li className={`ca-lore-item${retired ? " is-retired" : ""}`}>
      <div className="ca-lore-item__head">
        <strong>{item.title}</strong>
        <span className="ca-lore-item__preset">
          {t("companionAdmin.storyMemories.memoryId", { id: item.memory_id })} ·{" "}
          {formatDateTime(item.memory_time)}
        </span>
        {retired ? (
          <Badge tone="neutral">{t("companionAdmin.storyMemories.retired")}</Badge>
        ) : null}
      </div>
      {editing ? (
        <StoryMemoryForm
          initialTitle={item.title}
          initialText={item.content}
          busy={busy}
          submitLabel={t("companionAdmin.storyMemories.save")}
          onCancel={() => setEditing(false)}
          onSubmit={(title, text) => {
            void onSave(title, text).then((ok) => {
              if (ok) {
                setEditing(false);
              }
            });
          }}
        />
      ) : (
        <>
          <p className="ca-lore-item__text">{item.content}</p>
          <div className="ca-row">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={busy}
              onClick={() => setEditing(true)}
            >
              {t("companionAdmin.storyMemories.edit")}
            </Button>
            <Button
              type="button"
              variant={retired ? "secondary" : "ghost"}
              size="sm"
              disabled={busy}
              onClick={onToggleRetired}
            >
              {retired
                ? t("companionAdmin.storyMemories.restore")
                : t("companionAdmin.storyMemories.retire")}
            </Button>
          </div>
        </>
      )}
    </li>
  );
}

/**
 * The librarians' story memories: one central list per language and
 * librarian. Root edits, creates, retires, and restores them here; every
 * change applies at once to every account of that story language, and no
 * account or agent can change them.
 */
export function StoryMemoryTable() {
  const { t, formatNumber, locale: uiLocale } = useI18n();
  const [locale, setLocale] = useState<Locale>(uiLocale);
  const [preset, setPreset] = useState("");
  const [includeRetired, setIncludeRetired] = useState(true);
  const [creating, setCreating] = useState(false);
  const [newPreset, setNewPreset] = useState("");
  const presets = useListCompanionPresetsAdmin({
    query: { retry: false, staleTime: 60_000 },
  });
  const params: ListCompanionStoryMemoriesAdminParams = {
    locale,
    include_retired: includeRetired,
    ...(preset ? { preset } : {}),
  };
  const memories = useListCompanionStoryMemoriesAdmin(params, {
    query: { retry: false },
  });
  const create = useCreateCompanionStoryMemoryAdmin();
  const update = useUpdateCompanionStoryMemoryAdmin();
  const retire = useRetireCompanionStoryMemoryAdmin();
  const busy = create.isPending || update.isPending || retire.isPending;
  const run = useStoryRunner();
  const presetName = (id: string) =>
    presets.data?.find((item) => item.id === id)?.names[locale] ??
    presets.data?.find((item) => item.id === id)?.names.en ??
    id;
  const createPreset = newPreset || preset;

  return (
    <div className="ca-lore">
      <p className="ca-hint ca-story-intro" role="note">
        {t("companionAdmin.storyMemories.intro")}
      </p>
      <div className="ca-filters">
        <label className="ca-field">
          <span>{t("companionAdmin.storyMemories.filterPreset")}</span>
          <select
            className="input"
            value={preset}
            onChange={(event) => setPreset(event.target.value)}
          >
            <option value="">{t("companionAdmin.storyMemories.anyPreset")}</option>
            {(presets.data ?? []).map((item) => (
              <option key={item.id} value={item.id}>
                {item.names[uiLocale] ?? item.names.en ?? item.id}
              </option>
            ))}
          </select>
        </label>
        <label className="ca-field">
          <span>{t("companionAdmin.storyMemories.filterLocale")}</span>
          <select
            className="input"
            value={locale}
            onChange={(event) => setLocale(event.target.value as Locale)}
          >
            {LOCALES.map((item) => (
              <option key={item} value={item}>
                {t(`companionAdmin.locales.${item}`)}
              </option>
            ))}
          </select>
        </label>
        <label className="ca-field ca-field--inline">
          <input
            type="checkbox"
            checked={includeRetired}
            onChange={(event) => setIncludeRetired(event.target.checked)}
          />
          <span>{t("companionAdmin.storyMemories.includeRetired")}</span>
        </label>
        <Button
          type="button"
          size="sm"
          disabled={busy || creating}
          onClick={() => {
            setNewPreset(preset);
            setCreating(true);
          }}
        >
          {t("companionAdmin.storyMemories.new")}
        </Button>
      </div>

      {creating ? (
        <div className="ca-lore-form ca-lore-form--new">
          <label className="ca-field">
            <span>{t("companionAdmin.storyMemories.newFor")}</span>
            <select
              className="input"
              value={createPreset}
              onChange={(event) => setNewPreset(event.target.value)}
              disabled={busy}
            >
              <option value="" disabled>
                {t("companionAdmin.storyMemories.pickPreset")}
              </option>
              {(presets.data ?? []).map((item) => (
                <option key={item.id} value={item.id}>
                  {item.names[uiLocale] ?? item.names.en ?? item.id}
                </option>
              ))}
            </select>
            <small>
              {t("companionAdmin.storyMemories.newLocale", {
                locale: t(`companionAdmin.locales.${locale}`),
              })}
            </small>
          </label>
          <StoryMemoryForm
            initialTitle=""
            initialText=""
            busy={busy || createPreset === ""}
            submitLabel={t("companionAdmin.storyMemories.create")}
            onCancel={() => setCreating(false)}
            onSubmit={(title, text) => {
              void run(
                () =>
                  create.mutateAsync({
                    data: {
                      preset_id: createPreset,
                      locale,
                      content: text,
                      title: title.length > 0 ? title : null,
                    },
                  }),
                t("companionAdmin.storyMemories.created", {
                  name: presetName(createPreset),
                }),
              ).then((ok) => {
                if (ok) {
                  setCreating(false);
                }
              });
            }}
          />
        </div>
      ) : null}

      {memories.isPending ? (
        <Loader label={t("companionAdmin.world.loading")} />
      ) : null}
      {memories.isError ? (
        <p className="ca-hint" role="alert">
          {t("companionAdmin.world.loadError")}
        </p>
      ) : null}
      {memories.isSuccess ? (
        <>
          <p className="ca-filters__count">
            {t("companionAdmin.storyMemories.count", {
              count: formatNumber(memories.data.length),
            })}
          </p>
          {memories.data.length === 0 ? (
            <p className="ca-hint">{t("companionAdmin.storyMemories.empty")}</p>
          ) : (
            <ul className="ca-lore-list">
              {memories.data.map((item) => (
                <StoryMemoryItem
                  key={item.memory_id}
                  item={item}
                  busy={busy}
                  onSave={(title, text) =>
                    run(
                      () =>
                        update.mutateAsync({
                          memoryId: item.memory_id,
                          data: {
                            content: text,
                            ...(title.length > 0 ? { title } : {}),
                          },
                        }),
                      t("companionAdmin.storyMemories.saved"),
                    )
                  }
                  onToggleRetired={() =>
                    void run(
                      () => retire.mutateAsync({ memoryId: item.memory_id }),
                      item.status === "deprecated"
                        ? t("companionAdmin.storyMemories.restoredDone")
                        : t("companionAdmin.storyMemories.retiredDone"),
                    )
                  }
                />
              ))}
            </ul>
          )}
        </>
      ) : null}
    </div>
  );
}
