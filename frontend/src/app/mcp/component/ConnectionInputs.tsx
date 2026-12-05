import { useState } from "react";

import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useI18n, type TranslationKey } from "../../i18n";
import type { AuthKind, ConnectionDraft, HeaderRow } from "../hook/useConnectionDraft";
import { displayUrl, type ParseOutcome, type PreviewEntry } from "../mcp-config";

const AUTH_KINDS: readonly AuthKind[] = ["none", "bearer", "api_key_header", "custom"];
const MAX_HEADERS = 16;

function SecretInput({
  id,
  value,
  placeholder,
  autoFocus,
  describedBy,
  onChange,
}: {
  readonly id: string;
  readonly value: string;
  readonly placeholder?: string;
  readonly autoFocus?: boolean;
  readonly describedBy?: string;
  readonly onChange: (value: string) => void;
}) {
  const { t } = useI18n();
  const [shown, setShown] = useState(false);
  return (
    <span className="mcp-secret">
      <input
        id={id}
        className="input"
        type={shown ? "text" : "password"}
        autoComplete="off"
        spellCheck={false}
        value={value}
        placeholder={placeholder}
        aria-describedby={describedBy}
        data-autofocus={autoFocus ? "" : undefined}
        onChange={(event) => onChange(event.currentTarget.value)}
      />
      <button
        type="button"
        className="mcp-secret__toggle"
        aria-pressed={shown}
        onClick={() => setShown((current) => !current)}
      >
        {shown ? t("mcp.dialog.hide") : t("mcp.dialog.show")}
      </button>
    </span>
  );
}

/** One labelled secret, with "Leave blank to keep ••••abcd" when a key is stored. */
function SecretField({
  id,
  label,
  value,
  keptHint,
  autoFocus,
  onChange,
}: {
  readonly id: string;
  readonly label: string;
  readonly value: string;
  readonly keptHint: string | null;
  readonly autoFocus: boolean;
  readonly onChange: (value: string) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="field">
      <label className="field-label" htmlFor={id}>
        {label}
      </label>
      <SecretInput
        id={id}
        value={value}
        autoFocus={autoFocus}
        describedBy={keptHint ? `${id}-keep` : undefined}
        onChange={onChange}
      />
      {keptHint ? (
        <span className="field-help" id={`${id}-keep`}>
          {t("mcp.dialog.keepKey", { hint: keptHint })}
        </span>
      ) : null}
    </div>
  );
}

function parseMessage(parsed: ParseOutcome, t: ReturnType<typeof useI18n>["t"]): string | null {
  if (parsed.ok) return null;
  if (parsed.reason === "invalid_json" && parsed.line !== null) {
    return t("mcp.dialog.parse.invalid_json_line", { line: parsed.line });
  }
  return t(`mcp.dialog.parse.${parsed.reason}` as TranslationKey);
}

function EntryBadge({ entry }: { readonly entry: PreviewEntry }) {
  const { t } = useI18n();
  if (entry.status !== "ok") {
    return <Badge tone="neutral">{t(`mcp.dialog.status.${entry.status}` as TranslationKey)}</Badge>;
  }
  if (entry.placeholderHeaders.length > 0) {
    return <Badge tone="ochre">{t("mcp.dialog.needsKey")}</Badge>;
  }
  return <Badge tone="moss">{t("mcp.dialog.entryReady")}</Badge>;
}

/** Paste a `.mcp.json`; the preview lists its servers and asks for missing keys. */
export function PasteInput({ ids, draft }: { readonly ids: string; readonly draft: ConnectionDraft }) {
  const { t } = useI18n();
  const { text, setText, parsed, entries, selected, select, placeholders, setPlaceholder } =
    draft.paste;
  const invalid = !parsed.ok && parsed.reason !== "empty";
  const message = parseMessage(parsed, t);
  const usableCount = entries.filter((entry) => entry.status === "ok").length;
  return (
    <div className="mcp-form">
      <label className="field" htmlFor={`${ids}-paste`}>
        <span className="field-label">{t("mcp.dialog.pasteLabel")}</span>
        <textarea
          id={`${ids}-paste`}
          className="textarea mcp-paste"
          spellCheck={false}
          autoComplete="off"
          rows={7}
          value={text}
          placeholder={t("mcp.dialog.pastePlaceholder")}
          aria-invalid={invalid}
          aria-describedby={`${ids}-paste-help`}
          data-autofocus=""
          onChange={(event) => setText(event.currentTarget.value)}
        />
        <span className={invalid ? "field-error" : "field-help"} id={`${ids}-paste-help`}>
          {message ?? t("mcp.dialog.pasteHelp")}
        </span>
      </label>
      {entries.length > 0 ? (
        <fieldset className="mcp-entries">
          <legend className="field-label">{t("mcp.dialog.entriesLegend")}</legend>
          {entries.map((entry) => {
            const supported = entry.status === "ok";
            const checked = supported && selected?.name === entry.name;
            return (
              <div key={entry.name} className={`mcp-entry${supported ? "" : " is-disabled"}`}>
                <label className="mcp-entry__choice">
                  <input
                    type="radio"
                    name={`${ids}-entry`}
                    disabled={!supported}
                    checked={checked}
                    onChange={() => select(entry.name)}
                  />
                  <span className="mcp-entry__name">{entry.name}</span>
                  {entry.url ? <span className="mcp-entry__host">{displayUrl(entry.url)}</span> : null}
                  <EntryBadge entry={entry} />
                </label>
                {checked
                  ? entry.placeholderHeaders.map((header) => (
                      <div className="field mcp-entry__key" key={header}>
                        <label className="field-label" htmlFor={`${ids}-ph-${header}`}>
                          {t("mcp.dialog.keyFor", { header })}
                        </label>
                        <SecretInput
                          id={`${ids}-ph-${header}`}
                          value={placeholders[header] ?? ""}
                          onChange={(value) => setPlaceholder(header, value)}
                        />
                      </div>
                    ))
                  : null}
              </div>
            );
          })}
          {usableCount > 1 ? <p className="field-help">{t("mcp.dialog.oneAtATime")}</p> : null}
        </fieldset>
      ) : null}
    </div>
  );
}

/** Name, URL, and the sign-in kind with its secret fields. */
export function FormInput({
  ids,
  draft,
  focusSecret,
  keepCustom,
}: {
  readonly ids: string;
  readonly draft: ConnectionDraft;
  readonly focusSecret: boolean;
  readonly keepCustom: boolean;
}) {
  const { t } = useI18n();
  const form = draft.form;
  return (
    <div className="mcp-form">
      <label className="field" htmlFor={`${ids}-name`}>
        <span className="field-label">{t("mcp.dialog.name")}</span>
        <input
          id={`${ids}-name`}
          className="input"
          value={form.name}
          maxLength={80}
          placeholder={t("mcp.dialog.namePlaceholder")}
          onChange={(event) => form.setName(event.currentTarget.value)}
        />
        <span className="field-help">{t("mcp.dialog.nameHelp")}</span>
      </label>
      <label className="field" htmlFor={`${ids}-url`}>
        <span className="field-label">{t("mcp.dialog.url")}</span>
        <input
          id={`${ids}-url`}
          className="input"
          type="url"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          value={form.url}
          placeholder="https://mcp.example.com/mcp"
          onChange={(event) => form.setUrl(event.currentTarget.value)}
        />
        <span className="field-help">{t("mcp.dialog.urlHelp")}</span>
      </label>
      <label className="field" htmlFor={`${ids}-auth`}>
        <span className="field-label">{t("mcp.dialog.signIn")}</span>
        <select
          id={`${ids}-auth`}
          className="select"
          value={form.authKind}
          onChange={(event) => form.setAuthKind(event.currentTarget.value as AuthKind)}
        >
          {AUTH_KINDS.map((kind) => (
            <option key={kind} value={kind}>
              {t(`mcp.auth.${kind}` as TranslationKey)}
            </option>
          ))}
        </select>
      </label>
      {form.authKind === "bearer" ? (
        <SecretField
          id={`${ids}-token`}
          label={t("mcp.dialog.token")}
          value={form.token}
          keptHint={form.keptHint}
          autoFocus={focusSecret}
          onChange={form.setToken}
        />
      ) : null}
      {form.authKind === "api_key_header" ? (
        <div className="mcp-form__pair">
          <label className="field" htmlFor={`${ids}-header`}>
            <span className="field-label">{t("mcp.dialog.headerName")}</span>
            <input
              id={`${ids}-header`}
              className="input"
              autoComplete="off"
              spellCheck={false}
              value={form.apiKeyHeader}
              onChange={(event) => form.setApiKeyHeader(event.currentTarget.value)}
            />
          </label>
          <SecretField
            id={`${ids}-key`}
            label={t("mcp.dialog.headerValue")}
            value={form.token}
            keptHint={form.keptHint}
            autoFocus={focusSecret}
            onChange={form.setToken}
          />
        </div>
      ) : null}
      {form.authKind === "custom" ? (
        <CustomHeaders ids={ids} rows={form.headers} keepStored={keepCustom} onChange={form.setHeaders} />
      ) : null}
    </div>
  );
}

function CustomHeaders({
  ids,
  rows,
  keepStored,
  onChange,
}: {
  readonly ids: string;
  readonly rows: readonly HeaderRow[];
  readonly keepStored: boolean;
  readonly onChange: (rows: HeaderRow[]) => void;
}) {
  const { t } = useI18n();
  const update = (id: number, patch: Partial<HeaderRow>) =>
    onChange(rows.map((row) => (row.id === id ? { ...row, ...patch } : row)));
  const add = () =>
    onChange([...rows, { id: Math.max(0, ...rows.map((row) => row.id)) + 1, name: "", value: "" }]);
  return (
    <div className="mcp-headers">
      {rows.map((row) => (
        <div className="mcp-form__pair mcp-headers__row" key={row.id}>
          <label className="field" htmlFor={`${ids}-hn-${row.id}`}>
            <span className="field-label">{t("mcp.dialog.headerName")}</span>
            <input
              id={`${ids}-hn-${row.id}`}
              className="input"
              autoComplete="off"
              spellCheck={false}
              value={row.name}
              onChange={(event) => update(row.id, { name: event.currentTarget.value })}
            />
          </label>
          <div className="field">
            <label className="field-label" htmlFor={`${ids}-hv-${row.id}`}>
              {t("mcp.dialog.headerValue")}
            </label>
            <SecretInput
              id={`${ids}-hv-${row.id}`}
              value={row.value}
              placeholder={keepStored ? t("mcp.dialog.keepValue") : undefined}
              onChange={(value) => update(row.id, { value })}
            />
          </div>
          <Button
            variant="ghost"
            size="sm"
            iconOnly
            className="mcp-headers__remove"
            aria-label={t("mcp.dialog.removeHeader", { name: row.name || "—" })}
            onClick={() => onChange(rows.filter((item) => item.id !== row.id))}
          >
            <Icon name="close" size={14} />
          </Button>
        </div>
      ))}
      {rows.length < MAX_HEADERS ? (
        <Button variant="ghost" size="sm" onClick={add}>
          <Icon name="plus" size={14} />
          {t("mcp.dialog.addHeader")}
        </Button>
      ) : null}
    </div>
  );
}
