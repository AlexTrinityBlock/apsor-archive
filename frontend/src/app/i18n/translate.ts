import { getInitialLocale } from "./locale";
import { dictionaries, type Locale, type TranslationKey } from "./locales";

/** Values substituted into `{name}` placeholders. */
export type InterpolationVars = Readonly<Record<string, string | number>>;

/** The translate function exposed by `useI18n()`. */
export type Translate = (key: TranslationKey, vars?: InterpolationVars) => string;

/**
 * The stem of a counted message: a key family with `<stem>One` and
 * `<stem>Other`. Another CLDR category (`<stem>Few`, ...) must exist in every
 * locale, English included, because the key-parity check requires it;
 * `Other` is the fallback. Chinese selects only `other`, so its `One` keys
 * exist for parity and mirror `Other`.
 */
export type PluralKey = {
  [K in TranslationKey]: K extends `${infer Stem}Other`
    ? `${Stem}One` extends TranslationKey
      ? Stem
      : never
    : never;
}[TranslationKey];

/** The counted translate function exposed by `useI18n()` as `tp`. */
export type TranslatePlural = (
  key: PluralKey,
  count: number,
  vars?: InterpolationVars,
) => string;

function lookup(dictionary: unknown, key: string): string | null {
  let current: unknown = dictionary;
  for (const segment of key.split(".")) {
    if (typeof current !== "object" || current === null) {
      return null;
    }
    current = (current as Readonly<Record<string, unknown>>)[segment];
  }
  return typeof current === "string" ? current : null;
}

function interpolate(template: string, vars?: InterpolationVars): string {
  if (!vars) {
    return template;
  }
  return template.replace(/\{(\w+)\}/g, (match, name: string) => {
    const value = vars[name];
    return value === undefined ? match : String(value);
  });
}

/**
 * Resolves a dot-path key against the active locale, then English, then the
 * key itself. This keeps missing translations visible without breaking a page.
 */
export function translate(
  locale: Locale,
  key: TranslationKey,
  vars?: InterpolationVars,
): string {
  const active = lookup(dictionaries[locale], key);
  if (active !== null) {
    return interpolate(active, vars);
  }
  const fallback = lookup(dictionaries.en, key);
  if (fallback !== null) {
    return interpolate(fallback, vars);
  }
  return key;
}

const pluralRules = new Map<Locale, Intl.PluralRules>();

function pluralCategory(locale: Locale, count: number): Intl.LDMLPluralRule {
  let rules = pluralRules.get(locale);
  if (!rules) {
    rules = new Intl.PluralRules(locale);
    pluralRules.set(locale, rules);
  }
  return rules.select(count);
}

/**
 * Resolves a counted message with `Intl.PluralRules` for the locale: the key
 * `<stem>` plus the capitalized CLDR category (`One`, `Few`, ...), falling back
 * to `<stem>Other`, then to English. `{count}` is the caller's value if given,
 * else the raw number.
 */
export function translatePlural(
  locale: Locale,
  key: PluralKey,
  count: number,
  vars?: InterpolationVars,
): string {
  const category = pluralCategory(locale, count);
  const suffix = `${category[0].toUpperCase()}${category.slice(1)}`;
  const values = { count, ...vars };
  for (const dictionary of [dictionaries[locale], dictionaries.en]) {
    const template =
      lookup(dictionary, `${key}${suffix}`) ?? lookup(dictionary, `${key}Other`);
    if (template !== null) {
      return interpolate(template, values);
    }
  }
  return `${key}Other`;
}

let activeLocale: Locale | null = null;

/** Keeps non-React helpers (error mapping) aligned with the provider. */
export function setActiveLocale(locale: Locale): void {
  activeLocale = locale;
}

/** The current locale for non-React helpers, detected on first use. */
export function getActiveLocale(): Locale {
  return activeLocale ?? getInitialLocale();
}
