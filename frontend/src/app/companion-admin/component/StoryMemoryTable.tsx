import { useState } from "react";

import { Badge } from "../../component/Badge";
import { Loader } from "../../component/Loader";
import {
  useListCompanionPresetsAdmin,
  useListCompanionStoryMemoriesAdmin,
} from "../../generated-apis-types";
import type { ListCompanionStoryMemoriesAdminParams } from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";

type Locale = "en" | "zh-TW" | "zh-CN";

/** Global story memories: a read-only list per language and librarian. */
export function StoryMemoryTable() {
  const { t, formatNumber, formatDateTime } = useI18n();
  const [locale, setLocale] = useState<Locale>("en");
  const [preset, setPreset] = useState("");
  const presets = useListCompanionPresetsAdmin({
    query: { retry: false, staleTime: 60_000 },
  });
  const params: ListCompanionStoryMemoriesAdminParams = {
    locale,
    include_retired: true,
    ...(preset ? { preset } : {}),
  };
  const memories = useListCompanionStoryMemoriesAdmin(params, {
    query: { retry: false },
  });

  return (
    <div className="ca-lore">
      <div className="ca-filters">
        <label className="ca-field">
          <span>{t("companionAdmin.lore.filterPreset")}</span>
          <select
            className="input"
            value={preset}
            onChange={(event) => setPreset(event.target.value)}
          >
            <option value="">{t("companionAdmin.lore.anyPreset")}</option>
            {(presets.data ?? []).map((item) => (
              <option key={item.id} value={item.id}>
                {item.names.en ?? item.id}
              </option>
            ))}
          </select>
        </label>
        <label className="ca-field">
          <span>{t("companionAdmin.overrides.locale")}</span>
          <select
            className="input"
            value={locale}
            onChange={(event) => setLocale(event.target.value as Locale)}
          >
            {(["en", "zh-TW", "zh-CN"] as const).map((item) => (
              <option key={item} value={item}>
                {t(`companionAdmin.locales.${item}`)}
              </option>
            ))}
          </select>
        </label>
      </div>
      {memories.isPending ? (
        <Loader label={t("companionAdmin.world.loading")} />
      ) : (
        <>
          <p className="ca-filters__count">
            {t("companionAdmin.lore.count", {
              count: formatNumber(memories.data?.length ?? 0),
            })}
          </p>
          <ul className="ca-lore-list">
            {(memories.data ?? []).map((item) => (
              <li
                key={item.memory_id}
                className={`ca-lore-item${item.status === "deprecated" ? " is-retired" : ""}`}
              >
                <div className="ca-lore-item__head">
                  <strong>{item.title}</strong>
                  <span className="ca-lore-item__preset">
                    {formatDateTime(item.memory_time)}
                  </span>
                  {item.status === "deprecated" ? (
                    <Badge tone="neutral">{t("companionAdmin.lore.retired")}</Badge>
                  ) : null}
                </div>
                <p className="ca-lore-item__text">{item.content}</p>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
