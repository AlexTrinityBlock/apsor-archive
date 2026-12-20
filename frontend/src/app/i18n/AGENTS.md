# frontend/src/app/i18n/ — Agent Guide

The interface internationalization layer. It provides the typed translator, locale persistence and detection, locale-aware formatters, backend error/status mapping, and the English, Traditional Chinese, and Simplified Chinese dictionaries. It uses no external i18n package.

## Purpose

- Expose `useI18n()` with the active locale, `t`, the counted translator `tp`, and `Intl` formatters.
- Resolve dot-path keys from the active locale, then English, then the key itself.
- Keep all interface copy synchronized across `en`, `zh-TW`, and `zh-CN`.
- Translate known backend error codes and service-state values.
- Persist the reader's choice and keep `document.documentElement.lang` correct.

User-authored content, file and memory names, citations, model/provider names, tool names, URLs, code, and raw server detail are not translated.

## Architecture

- **Provider:** `I18nProvider.tsx` is the outermost app provider. It initializes from stored preference, then browser languages, then English. On change it updates the non-React active locale, document language, page title, and `localStorage` key `apsor-archive.locale`.
- **Lookup:** `translate.ts` walks dot paths such as `core.nav.library`. It falls back to English and then the key, and substitutes `{name}` placeholders from the optional variables object. `translatePlural` (`tp` in `useI18n()`) takes a key stem and a count, asks `Intl.PluralRules` for the locale's CLDR category, and reads `<stem>` plus that category (`One`, `Other`, ...), with `<stem>Other` as the fallback; `tp` fills `{count}` with the locale-formatted number unless the caller passes its own. English uses `One` and `Other`. Chinese has only `other`, so its `One` keys exist only for key parity and mirror the `Other` text. A category beyond `One`/`Other` (`Few`, `Many`, ...) must also exist in English and every other locale, because `check-i18n` enforces key parity. Copy that is not a count, such as an empty-selection label, is its own key read with `t`, never `tp` with a faked count. `PluralKey` types the stems.
- **Locales:** `locale.ts` defines `LOCALES`, native option labels, detection (`zh-TW`/`zh-Hant`, `zh-CN`/`zh-Hans`, `en`), storage, and document-language application. A bare `zh` resolves to Traditional Chinese.
- **Dictionaries:** `locales/index.ts` combines thirteen namespaces (`core`, `chat`, `library`, `memory`, `insights`, `settings`, `systemPrompt`, `companion`, `companionAdmin`, `mcp`, `connectors`, `trash`, `schedules`) for each locale. `insights` is non-obvious: it holds the Search, Timeline, and About (`about`) groups; `memory` also holds the saved-questions and profile groups. `TranslationKey` is derived from the English dictionary, so English is the type-level source of truth.
- **Parity:** `scripts/check-i18n.ts` flattens each namespace and reports missing or extra keys against English. Empty placeholder namespaces pass; a namespace with keys must match across all locales.
- **Errors:** `errors.ts` maps stable backend codes to `core.errors.*`, then shows the server detail verbatim for unknown codes, then a localized generic message. Provider/server text is never translated.
- **Statuses:** `status.ts` localizes the known service-state vocabulary and leaves unknown values verbatim.
- **Formatting:** `format.ts` creates `Intl.DateTimeFormat`, `Intl.NumberFormat`, and `Intl.RelativeTimeFormat` instances once per locale change, and formats byte sizes (binary units, digits for the locale). There is no second, locale-fixed formatter: `src/lib/format.ts` holds only string and path helpers.

## Key files

- `index.ts` — the public barrel (`useI18n`, `I18nProvider`, types); import from it rather than from internal files.
- `I18nProvider.tsx` — locale state, translator, formatters, document metadata, and `useI18n`.
- `locale.ts` — supported locales, native labels, detection, storage, and `lang`.
- `translate.ts` — dot-path lookup, interpolation, fallback, and active-locale bridge for non-React modules.
- `format.ts` — date, date-time, number, relative-time, and byte-size formatters.
- `errors.ts` — `ApiError` code mapping and the hook/plain-module variants.
- `status.ts` — service-state localization.
- `locales/index.ts` — dictionary composition, namespace list, key flattening, and parity helpers.
- `locales/en/*.ts` — English source-of-truth namespace files.
- `locales/zh-TW/*.ts` — Traditional Chinese namespace files.
- `locales/zh-CN/*.ts` — Simplified Chinese namespace files.
- `../../../scripts/check-i18n.ts` — locale key-parity check.

## Conventions

- Route every user-visible string through `t`: labels, descriptions, empty states, hints, validation, toasts, `title`, `aria-label`, and `aria-description`.
- English is the canonical locale and both Chinese locales stay complete: add the English key first, then add the identical key path to both Chinese dictionaries in the same change; never leave English text in a Chinese dictionary. Keep the object shape and semantic grouping aligned.
- Use semantic keys, not English sentences. Use `{name}` interpolation. For counts add paired `<stem>One`/`<stem>Other` keys and call `tp("<stem>", count)`; never choose the key with `count === 1` or write "(s)".
- Run `bun run i18n:check` after any dictionary change. It checks key parity, not wording or placeholder quality.
- Use `useI18n()` inside components and `translateApiError` for mapped failures. Use `getActiveLocale`/`translateApiErrorWithActiveLocale` only in plain modules that cannot call hooks.
- Do not read dictionaries directly from UI code or duplicate a translation. Import the typed `TranslationKey` when a key must be passed around.
- Use provider formatters (`formatDate`, `formatDateTime`, `formatNumber`, `formatRelative`, `formatBytes`) instead of ad hoc date, number, or size formatting.
- Keep locale native labels (`English`, `繁體中文`, `简体中文`) untranslated so readers recognize their own language.
- Add a namespace by creating it in all three locale directories, importing it in `locales/index.ts`, and extending both `TranslationDictionary` and `NAMESPACES`.
- Add a locale by extending `LOCALES`, adding every namespace file, wiring the dictionary and native option label, then running the key check.
- Do not translate user content or server/provider text. Do not assume the active translation exists; the English fallback is intentional.

## Verification

```bash
cd frontend
bun run i18n:check
bun run typecheck
bun run lint
```

Also switch all three locales on `/settings` and inspect auth, route errors, toasts, validation, and the Library, Settings, and Chat surfaces.

## Related guides

- [Application layer](../AGENTS.md)
- [Library](../library/AGENTS.md)
- [Settings](../settings/AGENTS.md)
- [Global styles](../../styles/AGENTS.md)
