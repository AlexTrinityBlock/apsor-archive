import { useId, useState, type FormEvent, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { Panel } from "../../component/Panel";
import { useToast } from "../../component/Toast";
import {
  getGetProviderRegistryQueryKey,
  useActivateProvider,
  useCreateProvider,
  useDeactivateProviderRow,
  useDeleteProvider,
  useGetProviderRegistry,
  useListReasoningEffortPresets,
  useReindexEmbeddings,
  useTestProvider,
  useUpdateProvider,
} from "../../generated-apis-types";
import type {
  EmbeddingReindexSchema,
  ProviderCapabilityReadSchema,
  ProviderCreateSchema,
  ProviderReadSchema,
  ProviderRegistryReadSchema,
  ProviderTestResultSchema,
  ProviderUpdateSchema,
} from "../../generated-apis-types/schemas";
import { useI18n, type Translate } from "../../i18n";
import { ApiError } from "../../../apis/fetch-client";
import {
  effortChoice,
  effortIsValid,
  reconcileEffort,
  type EffortChoice,
} from "../../../lib/reasoning-effort";
import {
  apiErrorMessage,
  isProviderKeyless,
  keySourceTone,
  providerConfiguredLabel,
  providerConfiguredTone,
  providerDisplayName,
  providerKeyLabel,
  providerKeySourceLabel,
  providerRegistryCardKey,
  providerStateLabel,
  providerStateTone,
  sourceLabel,
  sourceTone,
} from "./settings-utils";
import {
  BASE_URL_REQUIRED_PROVIDERS,
  autofillVendorFields,
  endpointExample,
  regionFor,
  vendorPreset,
  type AutofillField,
  type AutofillFields,
  type EndpointExample,
} from "./endpoint-examples";
import {
  invalidateProviderQueries,
  invalidateReindexQueries,
} from "./settings-invalidation";
import { ConfirmDialog } from "../../component/ConfirmDialog";

type Capability = ProviderReadSchema["capability"];

const CAPABILITY_ORDER: readonly Capability[] = [
  "chat",
  "embedding",
  "web_search",
  "web_fetch",
];

const PROVIDER_DEFAULT_MODELS: Readonly<Record<string, string>> = {
  anthropic: "claude-haiku-5-5",
  deepseek: "deepseek-flash",
  gemini: "gemini-4-carbon",
  hashing: "apsor-hash-384",
  mistral: "mistral-5-flash",
  none: "none",
  zai: "glm-5.3-flash",
};

const PROVIDER_DEFAULT_BASE_URLS: Readonly<Record<string, string>> = {
  anthropic: "https://api.anthropic.com",
  deepseek: "https://api.deepseek.com",
  gemini: "https://generativelanguage.googleapis.com",
  mistral: "https://api.mistral.ai",
  zai: "https://api.z.ai/api/paas/v4",
  // Chat only (this map is read for the chat capability): OpenAI's own API.
  openai: "https://api.openai.com/v1",
};

const KNOWN_DEFAULT_MODELS = new Set(Object.values(PROVIDER_DEFAULT_MODELS));

interface ProviderEditorDraft {
  readonly provider: string;
  readonly label: string;
  readonly model: string | null;
  readonly base_url: string | null;
  readonly dimension: number | null;
  readonly max_output_tokens: number | null;
  readonly supports_vision: boolean | null;
  readonly reasoning_effort: string | null;
  readonly model_version: string | null;
  readonly api_key: string | null;
  readonly clear_api_key: boolean;
  readonly activate: boolean;
  /** The save test's user message; sent once, never stored. */
  readonly test_prompt: string | null;
}

const TEST_PROMPT_MAX = 500;

/**
 * The save test's message to send; `null` sends nothing, so the server tests
 * with its default greeting. The field's `maxLength` keeps it within 500.
 */
function endpointTestPrompt(
  storesEndpointText: boolean,
  value: string,
): string | null {
  const trimmed = value.trim();
  return storesEndpointText && trimmed.length > 0 ? trimmed : null;
}

/** The chat endpoint's image-input setting; "auto" stores NULL. */
type VisionChoice = "auto" | "yes" | "no";

function visionChoice(value: boolean | null | undefined): VisionChoice {
  if (value === true) {
    return "yes";
  }
  return value === false ? "no" : "auto";
}

function readVisionChoice(value: string): VisionChoice {
  return value === "yes" || value === "no" ? value : "auto";
}

function visionValue(choice: VisionChoice): boolean | null {
  if (choice === "auto") {
    return null;
  }
  return choice === "yes";
}

/** Only a working chat endpoint stores an image-input setting. */
function visionPayload(
  capability: string,
  provider: string,
  choice: VisionChoice,
): boolean | null {
  return capability === "chat" && provider !== "none"
    ? visionValue(choice)
    : null;
}

function visionLabel(choice: VisionChoice, t: Translate): string {
  if (choice === "yes") {
    return t("settings.providers.visionYes");
  }
  return choice === "no"
    ? t("settings.providers.visionNo")
    : t("settings.providers.visionAuto");
}

interface ProviderEditorStateCreate {
  readonly mode: "create";
  readonly group: ProviderCapabilityReadSchema;
}

interface ProviderEditorStateEdit {
  readonly mode: "edit";
  readonly group: ProviderCapabilityReadSchema;
  readonly initial: ProviderReadSchema;
}

type ProviderEditorState = ProviderEditorStateCreate | ProviderEditorStateEdit;

interface ProviderTestState {
  readonly key: string;
  readonly result?: ProviderTestResultSchema;
  readonly error?: string;
}

function defaultModelFor(provider: string): string {
  return PROVIDER_DEFAULT_MODELS[provider] ?? "";
}

function nextModelFor(provider: string, current: string): string {
  const trimmed = current.trim();
  const nextDefault = PROVIDER_DEFAULT_MODELS[provider];
  if (nextDefault) {
    return trimmed.length === 0 || KNOWN_DEFAULT_MODELS.has(trimmed)
      ? nextDefault
      : current;
  }
  return KNOWN_DEFAULT_MODELS.has(trimmed) ? "" : current;
}

/** A chat endpoint names the kinds that have a deployment key to fall back to. */
function clearKeyHint(isEndpoint: boolean, t: Translate): string {
  return isEndpoint
    ? t("settings.providers.clearKeyHintEndpoint")
    : t("settings.providers.clearKeyHint");
}

function keyPlaceholder(
  provider: string,
  keyless: boolean,
  keyHint: string | null,
  t: Translate,
): string {
  if (keyless || provider === "none") {
    return t("settings.providers.keyPlaceholderNoKey");
  }
  if (keyHint) {
    return t("settings.providers.keyPlaceholderKeep", { hint: keyHint });
  }
  return t("settings.providers.keyPlaceholderPaste");
}

function baseUrlError(value: string, t: Translate): string | null {
  if (value.length === 0) {
    return null;
  }
  if (value.length > 500) {
    return t("settings.providers.errors.baseUrlMax");
  }
  try {
    const url = new URL(value);
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      return t("settings.providers.errors.baseUrlProtocol");
    }
    if (url.username.length > 0 || url.password.length > 0) {
      return t("settings.providers.errors.baseUrlCredentials");
    }
  } catch {
    return t("settings.providers.errors.baseUrlInvalid");
  }
  return null;
}

function dimensionResult(
  value: string,
  t: Translate,
): { readonly value: number | null; readonly error: string | null } {
  const trimmed = value.trim();
  if (trimmed.length === 0) {
    return { value: null, error: null };
  }
  const parsed = Number(trimmed);
  if (!Number.isInteger(parsed) || parsed < 16 || parsed > 4096) {
    return {
      value: null,
      error: t("settings.providers.errors.dimension"),
    };
  }
  return { value: parsed, error: null };
}

function maxOutputResult(
  value: string,
  t: Translate,
): { readonly value: number | null; readonly error: string | null } {
  const trimmed = value.trim();
  if (trimmed.length === 0) {
    return { value: null, error: null };
  }
  const parsed = Number(trimmed);
  if (!Number.isInteger(parsed) || parsed < 256 || parsed > 131072) {
    return {
      value: null,
      error: t("settings.providers.errors.maxOutputTokens"),
    };
  }
  return { value: parsed, error: null };
}

function providerDefaultBaseUrl(
  group: ProviderCapabilityReadSchema,
  provider: string,
): string | null {
  if (group.capability !== "chat") {
    return group.default_base_url;
  }
  if (BASE_URL_REQUIRED_PROVIDERS.has(provider)) {
    return null;
  }
  return (
    PROVIDER_DEFAULT_BASE_URLS[provider] ?? group.default_base_url
  );
}

function vectorBadgeLabel(
  pending: boolean,
  enabled: boolean | undefined,
  isError: boolean,
  t: Translate,
): string {
  if (pending) {
    return t("settings.providers.vectorReading");
  }
  if (isError) {
    return t("settings.providers.vectorUnavailable");
  }
  return enabled
    ? t("settings.providers.vectorOn")
    : t("settings.providers.vectorOff");
}

function capabilityLabel(capability: Capability, t: Translate): string {
  switch (capability) {
    case "chat":
      return t("settings.providers.capabilityChat");
    case "embedding":
      return t("settings.providers.capabilityEmbedding");
    case "web_search":
      return t("settings.providers.capabilityWebSearch");
    case "web_fetch":
      return t("settings.providers.capabilityWebFetch");
  }
}

function capabilityTitle(capability: Capability, t: Translate): string {
  switch (capability) {
    case "chat":
      return t("settings.providers.capabilityTitleChat");
    case "embedding":
      return t("settings.providers.capabilityTitleEmbedding");
    case "web_search":
      return t("settings.providers.capabilityTitleWebSearch");
    case "web_fetch":
      return t("settings.providers.capabilityTitleWebFetch");
  }
}

function capabilityDescription(capability: Capability, t: Translate): string {
  switch (capability) {
    case "chat":
      return t("settings.providers.capabilityDescriptionChat");
    case "embedding":
      return t("settings.providers.capabilityDescriptionEmbedding");
    case "web_search":
      return t("settings.providers.capabilityDescriptionWebSearch");
    case "web_fetch":
      return t("settings.providers.capabilityDescriptionWebFetch");
  }
}

function providerSummaryParts(
  config: ProviderReadSchema,
  supportsModel: boolean,
  supportsDimension: boolean,
  t: Translate,
): readonly string[] {
  const parts: string[] = [providerDisplayName(config.provider)];
  if (supportsModel && config.model) {
    parts.push(config.model);
  }
  if (config.reasoning_effort) {
    parts.push(
      t("settings.providers.endpoint.effortSummary", {
        effort: config.reasoning_effort,
      }),
    );
  }
  if (config.model_version) {
    parts.push(config.model_version);
  }
  if (config.base_url) {
    parts.push(config.base_url);
  }
  if (
    config.max_output_tokens !== null &&
    config.max_output_tokens !== undefined
  ) {
    parts.push(
      t("settings.providers.maxOutputSummary", {
        tokens: String(config.max_output_tokens),
      }),
    );
  }
  if (supportsDimension) {
    parts.push(
      config.dimension === null
        ? t("settings.providers.providerDefault")
        : t("settings.providers.dimension", {
            dimension: String(config.dimension),
          }),
    );
  }
  return parts;
}

function testTargetKey(capability: string, providerId: number): string {
  return `${capability}:${providerId}`;
}

function chainRoleLabel(position: number, t: Translate): string {
  if (position === 0) {
    return t("settings.providers.chainPrimary");
  }
  return t("settings.providers.chainBackup", { index: String(position) });
}

function chainErrorMessage(
  error: unknown,
  capability: Capability,
  t: Translate,
): string {
  if (error instanceof ApiError && error.code === "endpoint_test_failed") {
    return t("settings.providers.endpoint.testFailedOnSave", {
      detail: error.detail,
    });
  }
  const message = apiErrorMessage(error);
  if (
    capability === "embedding" &&
    /embedding backups|vector index/i.test(message)
  ) {
    return t("settings.providers.errors.embeddingChainMismatch");
  }
  return message;
}

function embeddingChainWouldMismatch(
  group: ProviderCapabilityReadSchema,
  initial: ProviderReadSchema | undefined,
  values: {
    readonly provider: string;
    readonly model: string | null;
    readonly dimension: number | null;
  },
  activate: boolean,
): boolean {
  const proposed = group.chain.map((row) =>
    row.id === initial?.id
      ? values
      : {
          provider: row.provider,
          model: row.model,
          dimension: row.dimension,
        },
  );
  if ((!initial || !initial.is_active) && activate) {
    proposed.push(values);
  }
  const anchor = proposed[0];
  if (anchor === undefined) {
    return false;
  }
  if (anchor.provider === "none") {
    return proposed.length > 1;
  }
  return proposed.some(
    (row) =>
      row.provider !== "none" &&
      (row.model !== anchor.model || row.dimension !== anchor.dimension),
  );
}

type EditorSavingState = "idle" | "saving" | "testing";

/** A chat endpoint that stores a model is tested before it is saved. */
function editorSavingState(
  saving: boolean,
  testsOnSave: boolean,
): EditorSavingState {
  if (!saving) {
    return "idle";
  }
  return testsOnSave ? "testing" : "saving";
}

function editorSubmitLabel(
  isEndpoint: boolean,
  editing: boolean,
  saving: EditorSavingState,
  t: Translate,
): string {
  if (saving === "testing") {
    // Saving an AI endpoint runs the endpoint test first.
    return t("settings.providers.endpoint.testingAndSaving");
  }
  if (saving === "saving") {
    return t("settings.providers.saving");
  }
  if (isEndpoint) {
    return editing
      ? t("settings.providers.endpoint.submitSave")
      : t("settings.providers.endpoint.submitAdd");
  }
  return editing
    ? t("settings.providers.submitSave")
    : t("settings.providers.submitAdd");
}

/** The base URL help: the provider default, or a kind's required-URL example. */
function baseUrlHelpText(
  defaultBaseUrl: string | null,
  example: EndpointExample,
  t: Translate,
): string {
  if (defaultBaseUrl) {
    return t("settings.providers.baseUrlHelpDefault", { url: defaultBaseUrl });
  }
  if (example.baseUrlHelp) {
    return t(example.baseUrlHelp.key, example.baseUrlHelp.values);
  }
  return t("settings.providers.baseUrlHelp");
}

/**
 * A native vendor kind's extras: its API region (Z.ai's international and
 * mainland China platforms), a link to the vendor's API key page, and a note
 * that the model's reasoning is shown live.
 */
function VendorEndpointFields({
  fieldId,
  provider,
  baseUrl,
  disabled,
  onRegionChange,
}: {
  readonly fieldId: string;
  readonly provider: string;
  readonly baseUrl: string;
  readonly disabled: boolean;
  readonly onRegionChange: (baseUrl: string) => void;
}) {
  const { t } = useI18n();
  const preset = vendorPreset(provider);
  if (preset === null) {
    return null;
  }
  const region = regionFor(preset, baseUrl);
  const keyPage = (region ?? preset.regions[0])?.apiKeyUrl;
  const regionFieldId = `${fieldId}-region`;
  return (
    <div className="field registry-form__wide">
      {preset.regions.length > 1 ? (
        <>
          <label className="field-label" htmlFor={regionFieldId}>
            {t("settings.providers.vendor.fieldRegion")}
          </label>
          <select
            id={regionFieldId}
            className="select"
            value={region?.id ?? ""}
            onChange={(event) => {
              const next = preset.regions.find(
                (item) => item.id === event.target.value,
              );
              if (next) {
                onRegionChange(next.baseUrl);
              }
            }}
            disabled={disabled}
          >
            {region === null ? (
              <option value="">{t("settings.providers.vendor.regionCustom")}</option>
            ) : null}
            {preset.regions.map((item) => (
              <option key={item.id} value={item.id}>
                {t(item.labelKey)}
              </option>
            ))}
          </select>
        </>
      ) : null}
      <span className="field-help">
        {keyPage ? (
          <>
            <a href={keyPage} target="_blank" rel="noopener noreferrer">
              {t("settings.providers.vendor.apiKeyLink", {
                vendor: providerDisplayName(provider),
              })}
            </a>{" "}
          </>
        ) : null}
        {t("settings.providers.vendor.reasoningLive")}
      </span>
    </div>
  );
}

/** Chat rows are AI endpoints with a required name and a "default model". */
function editorLabelCopy(
  isEndpoint: boolean,
  provider: string,
  t: Translate,
): {
  readonly label: string;
  readonly placeholder: string;
  readonly help: string;
  readonly model: string;
} {
  if (isEndpoint) {
    return {
      label: t("settings.providers.endpoint.fieldName"),
      placeholder: t(endpointExample(provider).nameKey),
      help: t("settings.providers.endpoint.nameHelp"),
      model: t("settings.providers.endpoint.fieldModel"),
    };
  }
  return {
    label: t("settings.providers.fieldLabel"),
    placeholder: providerDisplayName(provider),
    help: t("settings.providers.labelHelp"),
    model: t("settings.providers.fieldModel"),
  };
}

/** Validate the name, default effort, and version note of an editor draft. */
function endpointTextError(
  values: {
    readonly isEndpoint: boolean;
    readonly label: string;
    readonly effort: string;
    readonly version: string;
    readonly choice: EffortChoice;
  },
  t: Translate,
): string | null {
  if (values.isEndpoint && values.label.length === 0) {
    return t("settings.providers.endpoint.nameRequired");
  }
  if (values.label.length > 80) {
    return t("settings.providers.errors.labelMax");
  }
  if (values.effort.trim().length > 32) {
    return t("settings.providers.endpoint.effortMax");
  }
  if (values.isEndpoint && !effortIsValid(values.choice, values.effort)) {
    return t("settings.providers.endpoint.effortInvalid", {
      family:
        values.choice.kind === "preset" ? values.choice.preset.family : "",
    });
  }
  if (values.version.trim().length > 64) {
    return t("settings.providers.endpoint.versionMax");
  }
  return null;
}

/** A chat-only optional text value; blank or not applicable is `null`. */
function endpointTextValue(applies: boolean, value: string): string | null {
  const trimmed = value.trim();
  return applies && trimmed.length > 0 ? trimmed : null;
}

function deleteActionLabel(capability: Capability, t: Translate): string {
  return capability === "chat"
    ? t("settings.providers.endpoint.deleteAction")
    : t("settings.providers.deleteProvider");
}

/** The label of one effort dropdown entry. */
function effortOptionLabel(
  value: string,
  flags: { readonly recommended: boolean; readonly providerDefault: boolean },
  choice: EffortChoice,
  t: Translate,
): string {
  let base: string;
  if (value.length > 0) {
    base = value;
  } else if (choice.omitDisablesThinking) {
    base = t("settings.providers.endpoint.effortOmitThinkingOff");
  } else if (choice.kind === "preset" && choice.preset.provider_default) {
    base = t("settings.providers.endpoint.effortOmitDefaultIs", {
      effort: choice.preset.provider_default,
    });
  } else {
    base = t("settings.providers.endpoint.effortOmitDefault");
  }
  const notes: string[] = [];
  if (flags.recommended) {
    notes.push(t("settings.providers.endpoint.effortRecommended"));
  }
  if (flags.providerDefault && value.length > 0) {
    notes.push(t("settings.providers.endpoint.effortProviderDefault"));
  }
  return notes.length > 0 ? `${base} (${notes.join(", ")})` : base;
}

/** The help line under the effort control. */
function effortHelp(choice: EffortChoice, t: Translate): string {
  if (choice.kind === "free") {
    return t("settings.providers.endpoint.effortHelpFree");
  }
  if (choice.preset.efforts.length === 0) {
    return t("settings.providers.endpoint.effortHelpNoEffort", {
      family: choice.preset.family,
    });
  }
  return t("settings.providers.endpoint.effortHelpPreset", {
    family: choice.preset.family,
  });
}

/** The AI endpoint's reasoning effort and model-version note. */
function EndpointDefaultFields({
  fieldId,
  choice,
  effort,
  version,
  disabled,
  onEffortChange,
  onVersionChange,
}: {
  readonly fieldId: string;
  readonly choice: EffortChoice;
  readonly effort: string;
  readonly version: string;
  readonly disabled: boolean;
  readonly onEffortChange: (value: string) => void;
  readonly onVersionChange: (value: string) => void;
}) {
  const { t } = useI18n();
  const effortFieldId = `${fieldId}-effort`;
  const effortListId = `${fieldId}-efforts`;
  const effortHelpId = `${fieldId}-effort-help`;
  const versionFieldId = `${fieldId}-version`;
  const current = effort.trim();
  const stale =
    choice.kind === "preset" &&
    !choice.options.some((option) => option.value === current);
  return (
    <>
      <label className="field" htmlFor={effortFieldId}>
        <span className="field-label">
          {t("settings.providers.endpoint.fieldEffort")}
        </span>
        {choice.kind === "preset" ? (
          <select
            id={effortFieldId}
            className="select"
            value={current}
            onChange={(event) => onEffortChange(event.target.value)}
            disabled={disabled}
            aria-describedby={effortHelpId}
            aria-invalid={stale ? true : undefined}
          >
            {choice.options.map((option) => (
              <option key={option.value || "omit"} value={option.value}>
                {effortOptionLabel(option.value, option, choice, t)}
              </option>
            ))}
            {stale ? (
              <option value={current}>
                {t("settings.providers.endpoint.effortUnsupported", {
                  effort: current,
                })}
              </option>
            ) : null}
          </select>
        ) : (
          <>
            <input
              id={effortFieldId}
              className="input registry-input"
              type="text"
              value={effort}
              list={effortListId}
              onChange={(event) => onEffortChange(event.target.value)}
              maxLength={32}
              spellCheck={false}
              autoCapitalize="none"
              autoComplete="off"
              disabled={disabled}
              aria-describedby={effortHelpId}
              placeholder={
                choice.omitDisablesThinking
                  ? t("settings.providers.endpoint.effortOmitThinkingOff")
                  : t("settings.providers.endpoint.effortPlaceholder")
              }
            />
            <datalist id={effortListId}>
              {choice.suggestions.map((suggestion) => (
                <option key={suggestion} value={suggestion} />
              ))}
            </datalist>
          </>
        )}
        <span className="field-help" id={effortHelpId}>
          {effortHelp(choice, t)}
        </span>
      </label>
      <label className="field" htmlFor={versionFieldId}>
        <span className="field-label">
          {t("settings.providers.endpoint.fieldVersion")}
        </span>
        <input
          id={versionFieldId}
          className="input registry-input"
          type="text"
          value={version}
          onChange={(event) => onVersionChange(event.target.value)}
          maxLength={64}
          spellCheck={false}
          autoComplete="off"
          disabled={disabled}
          placeholder={t("settings.providers.endpoint.versionPlaceholder")}
        />
        <span className="field-help">
          {t("settings.providers.endpoint.versionHelp")}
        </span>
      </label>
    </>
  );
}

function editorTitle(isEndpoint: boolean, editing: boolean, t: Translate): string {
  if (isEndpoint) {
    return editing
      ? t("settings.providers.endpoint.editTitle")
      : t("settings.providers.endpoint.addTitle");
  }
  return editing
    ? t("settings.providers.editTitle")
    : t("settings.providers.addTitle");
}

function createPayload(draft: ProviderEditorDraft): ProviderCreateSchema {
  return {
    provider: draft.provider,
    label: draft.label,
    model: draft.model,
    base_url: draft.base_url,
    dimension: draft.dimension,
    max_output_tokens: draft.max_output_tokens,
    supports_vision: draft.supports_vision,
    reasoning_effort: draft.reasoning_effort,
    model_version: draft.model_version,
    api_key: draft.api_key,
    activate: draft.activate,
    test_prompt: draft.test_prompt,
  };
}

function updatePayload(draft: ProviderEditorDraft): ProviderUpdateSchema {
  return {
    provider: draft.provider,
    label: draft.label,
    model: draft.model,
    base_url: draft.base_url,
    dimension: draft.dimension,
    max_output_tokens: draft.max_output_tokens,
    supports_vision: draft.supports_vision,
    reasoning_effort: draft.reasoning_effort,
    model_version: draft.model_version,
    api_key: draft.api_key,
    clear_api_key: draft.clear_api_key,
    activate: draft.activate,
    test_prompt: draft.test_prompt,
  };
}

function ProviderTestLog({
  result,
  error,
  title,
}: {
  readonly result: ProviderTestResultSchema | null;
  readonly error: string | null;
  readonly title: string;
}) {
  const { t, formatNumber } = useI18n();
  if (!result && !error) {
    return null;
  }

  if (error) {
    return (
      <div className="vault-log is-error" role="alert">
        <span className="vault-log__line vault-log__line--info">
          {t("settings.providers.testLogConfig", { title })}
        </span>
        <span className="vault-log__line vault-log__line--error">
          {t("settings.providers.testLogFailed")}
          {error}
        </span>
      </div>
    );
  }

  if (!result) {
    return null;
  }

  return (
    <div
      className={result.ok ? "vault-log is-ok" : "vault-log is-error"}
      role="status"
      aria-live="polite"
    >
      <span className="vault-log__line vault-log__line--info">
        {t("settings.providers.testLogConfig", { title })}
      </span>
      <span
        className={
          result.ok
            ? "vault-log__line vault-log__line--ok"
            : "vault-log__line vault-log__line--error"
        }
      >
        {t("settings.providers.testLogResult", {
          status: result.ok
            ? t("settings.providers.testStatusOk")
            : t("settings.providers.testStatusFailed"),
          provider: providerDisplayName(result.provider),
          label: result.label,
          latency: formatNumber(result.latency_ms),
        })}
      </span>
      <span className="vault-log__line vault-log__line--detail">
        {t("settings.providers.testLogDetail", { detail: result.detail })}
      </span>
    </div>
  );
}

function ProviderFormCheck({
  label,
  hint,
  checked,
  disabled,
  onChange,
}: {
  readonly label: string;
  readonly hint: string;
  readonly checked: boolean;
  readonly disabled: boolean;
  readonly onChange: (checked: boolean) => void;
}) {
  return (
    <div className="registry-check-field">
      <label className="registry-check">
        <input
          type="checkbox"
          checked={checked}
          disabled={disabled}
          onChange={(event) => onChange(event.target.checked)}
        />
        <span>{label}</span>
      </label>
      <p className="settings-hint">{hint}</p>
    </div>
  );
}

function ProviderEditorDialog({
  group,
  initial,
  saving,
  error,
  onClose,
  onSubmit,
}: {
  readonly group: ProviderCapabilityReadSchema;
  readonly initial?: ProviderReadSchema;
  readonly saving: boolean;
  readonly error: string | null;
  readonly onClose: () => void;
  readonly onSubmit: (draft: ProviderEditorDraft) => void;
}) {
  const { t } = useI18n();
  const formId = useId();
  const fieldId = useId();
  const [provider, setProvider] = useState(
    initial?.provider ??
      group.allowed_providers.find((item) => item !== "none") ??
      group.allowed_providers[0] ??
      "none",
  );
  const [label, setLabel] = useState(initial?.label ?? "");
  const [model, setModel] = useState(
    initial?.model ?? defaultModelFor(initial?.provider ?? provider),
  );
  const [baseUrl, setBaseUrl] = useState(initial?.base_url ?? "");
  const [dimension, setDimension] = useState(
    initial?.dimension === null || initial?.dimension === undefined
      ? ""
      : String(initial.dimension),
  );
  const [maxOutput, setMaxOutput] = useState(
    initial?.max_output_tokens === null ||
      initial?.max_output_tokens === undefined
      ? ""
      : String(initial.max_output_tokens),
  );
  const [vision, setVision] = useState<VisionChoice>(
    visionChoice(initial?.supports_vision),
  );
  const [effort, setEffort] = useState(initial?.reasoning_effort ?? "");
  const [modelVersion, setModelVersion] = useState(
    initial?.model_version ?? "",
  );
  const [apiKey, setApiKey] = useState("");
  const [clearKey, setClearKey] = useState(false);
  const [activate, setActivate] = useState(
    initial ? initial.is_active : true,
  );
  const [testPrompt, setTestPrompt] = useState(() =>
    t("settings.providers.endpoint.testPromptDefault"),
  );
  const [formError, setFormError] = useState<string | null>(null);
  // Autofill of a vendor kind's starting values: what the person typed into
  // is never replaced, and only what autofill wrote may be replaced again.
  const [touched, setTouched] = useState<ReadonlySet<AutofillField>>(
    () => new Set(),
  );
  const [autofilled, setAutofilled] = useState<Partial<AutofillFields>>({});
  const touch = (field: AutofillField) => {
    setTouched((current) =>
      current.has(field) ? current : new Set([...current, field]),
    );
  };

  const supportsMaxOutput = group.capability === "chat";
  // The effort dropdown follows the provider kind and the typed model live,
  // from the backend-owned preset catalog (root only, like this panel).
  const presetsQuery = useListReasoningEffortPresets({
    query: {
      enabled: group.capability === "chat",
      retry: false,
      staleTime: 300_000,
    },
  });
  const choice = effortChoice(presetsQuery.data, provider, model);
  /** Keep a still-valid effort, otherwise preselect the recommended one. */
  const followEffort = (nextProvider: string, nextModel: string) => {
    if (group.capability !== "chat") {
      return;
    }
    const nextChoice = effortChoice(presetsQuery.data, nextProvider, nextModel);
    setEffort((current) => reconcileEffort(nextChoice, current));
  };
  // Chat rows are AI endpoints: a required name plus the defaults an account
  // assignment inherits (model, reasoning effort) and a model-version note.
  const isEndpoint = group.capability === "chat";
  const defaultBaseUrl = providerDefaultBaseUrl(group, provider);

  const keyless = group.keyless_providers.includes(provider);
  const isNone = provider === "none";
  const storesEndpointText = isEndpoint && !isNone;
  const activeLocked = initial?.is_active === true;
  const canClearKey =
    initial !== undefined &&
    initial.id !== null &&
    initial.key_source === "database" &&
    !keyless;
  const keyDisabled = saving || keyless || isNone || clearKey;
  const keyHint = initial?.key_hint ?? null;

  const providerFieldId = `${fieldId}-provider`;
  const labelFieldId = `${fieldId}-label`;
  const modelFieldId = `${fieldId}-model`;
  const baseUrlFieldId = `${fieldId}-base-url`;
  const dimensionFieldId = `${fieldId}-dimension`;
  const maxOutputFieldId = `${fieldId}-max-output`;
  const visionFieldId = `${fieldId}-vision`;
  const keyFieldId = `${fieldId}-key`;
  const testPromptFieldId = `${fieldId}-test-prompt`;
  const testPromptHelpId = `${fieldId}-test-prompt-help`;
  const submitLabel = editorSubmitLabel(
    isEndpoint,
    initial !== undefined,
    editorSavingState(saving, storesEndpointText),
    t,
  );
  const labelCopy = editorLabelCopy(isEndpoint, provider, t);
  // Chat endpoint placeholders follow the provider kind (examples only).
  const example = endpointExample(isEndpoint ? provider : "");

  const handleProviderChange = (next: string) => {
    setFormError(null);
    setProvider(next);
    setClearKey(false);
    if (next === "none") {
      setModel("none");
      setBaseUrl("");
      setDimension("");
      setMaxOutput("");
      setVision("auto");
      setEffort("");
      setModelVersion("");
      setApiKey("");
      setActivate(false);
      return;
    }
    if (next === "hashing") {
      setBaseUrl("");
      setApiKey("");
      setDimension((current) => (current.trim().length === 0 ? "384" : current));
    }
    if (provider === "none") {
      setActivate(initial ? initial.is_active : true);
    }
    const nextModel = nextModelFor(next, model);
    setModel(nextModel);
    if (group.capability !== "chat") {
      return;
    }
    const nextEffort = reconcileEffort(
      effortChoice(presetsQuery.data, next, nextModel),
      effort,
    );
    const filled = autofillVendorFields(
      next,
      { label, baseUrl, effort: nextEffort, maxOutput },
      touched,
      autofilled,
    );
    setLabel(filled.values.label);
    setBaseUrl(filled.values.baseUrl);
    setEffort(filled.values.effort);
    setMaxOutput(filled.values.maxOutput);
    setAutofilled(filled.filled);
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmedLabel = label.trim();
    const textError = endpointTextError(
      {
        isEndpoint,
        label: trimmedLabel,
        effort,
        version: modelVersion,
        choice,
      },
      t,
    );
    if (textError) {
      setFormError(textError);
      return;
    }
    const trimmedModel = model.trim();
    if (group.supports_model && !isNone && trimmedModel.length === 0) {
      setFormError(t("settings.providers.errors.modelRequired"));
      return;
    }
    const trimmedBaseUrl = baseUrl.trim();
    if (BASE_URL_REQUIRED_PROVIDERS.has(provider) && trimmedBaseUrl.length === 0) {
      setFormError(t("settings.providers.errors.baseUrlRequired"));
      return;
    }
    const urlError = baseUrlError(trimmedBaseUrl, t);
    if (urlError) {
      setFormError(urlError);
      return;
    }
    const parsedDimension = dimensionResult(dimension, t);
    if (group.supports_dimension && parsedDimension.error) {
      setFormError(parsedDimension.error);
      return;
    }
    const parsedMaxOutput = maxOutputResult(maxOutput, t);
    if (parsedMaxOutput.error) {
      setFormError(parsedMaxOutput.error);
      return;
    }
    const trimmedKey = apiKey.trim();
    if (trimmedKey.length > 500) {
      setFormError(t("settings.providers.errors.apiKeyMax"));
      return;
    }

    let modelValue: string | null = null;
    if (group.supports_model) {
      modelValue = isNone ? "none" : trimmedModel;
    }
    let baseValue: string | null = null;
    if (!isNone && provider !== "hashing" && trimmedBaseUrl.length > 0) {
      baseValue = trimmedBaseUrl;
    }
    const dimensionValue =
      group.supports_dimension && !isNone ? parsedDimension.value : null;

    // Catch an embedding model/dimension mismatch before the request so the
    // operator sees localized copy. The backend still enforces this rule.
    const joinsChain = initial ? initial.is_active : activate;
    if (
      group.capability === "embedding" &&
      joinsChain &&
      !isNone &&
      embeddingChainWouldMismatch(
        group,
        initial,
        {
          provider,
          model: modelValue,
          dimension: dimensionValue,
        },
        activate,
      )
    ) {
      setFormError(t("settings.providers.errors.embeddingChainMismatch"));
      return;
    }

    setFormError(null);
    onSubmit({
      provider,
      label: trimmedLabel,
      model: modelValue,
      base_url: baseValue,
      dimension: dimensionValue,
      max_output_tokens:
        supportsMaxOutput && !isNone ? parsedMaxOutput.value : null,
      supports_vision: visionPayload(group.capability, provider, vision),
      reasoning_effort: endpointTextValue(storesEndpointText, effort),
      model_version: endpointTextValue(storesEndpointText, modelVersion),
      api_key: trimmedKey.length > 0 ? trimmedKey : null,
      clear_api_key: clearKey,
      activate: isNone ? false : activate,
      test_prompt: endpointTestPrompt(storesEndpointText, testPrompt),
    });
  };

  return (
    <ConfirmDialog
      eyebrow={t("settings.providers.editorEyebrow", {
        capability: capabilityLabel(group.capability, t),
      })}
      title={editorTitle(isEndpoint, initial !== undefined, t)}
      description={capabilityDescription(group.capability, t)}
      onClose={onClose}
      actions={
        <>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={onClose}
            disabled={saving}
          >
            {t("settings.common.cancel")}
          </Button>
          <Button
            type="submit"
            form={formId}
            variant="ink"
            size="sm"
            disabled={saving}
          >
            {submitLabel}
          </Button>
        </>
      }
    >
      <form
        id={formId}
        className="registry-form"
        onSubmit={handleSubmit}
        aria-busy={saving}
        noValidate
      >
        <div className="registry-form__grid">
          <label className="field" htmlFor={providerFieldId}>
            <span className="field-label">
              {t("settings.providers.fieldProvider")}
            </span>
            <select
              id={providerFieldId}
              className="select"
              value={provider}
              onChange={(event) => handleProviderChange(event.target.value)}
              disabled={saving}
              data-autofocus
            >
              {group.allowed_providers.map((option) => (
                <option key={option} value={option}>
                  {providerDisplayName(option)}
                </option>
              ))}
            </select>
            <span className="field-help">
              {t("settings.providers.providerHelp")}
            </span>
          </label>

          <label className="field" htmlFor={labelFieldId}>
            <span className="field-label">{labelCopy.label}</span>
            <input
              id={labelFieldId}
              className="input"
              type="text"
              value={label}
              onChange={(event) => {
                setLabel(event.target.value);
                touch("label");
                setFormError(null);
              }}
              maxLength={80}
              required={isEndpoint}
              aria-required={isEndpoint ? true : undefined}
              placeholder={labelCopy.placeholder}
              disabled={saving}
            />
            <span className="field-help">{labelCopy.help}</span>
          </label>

          {group.supports_model ? (
            <label className="field" htmlFor={modelFieldId}>
              <span className="field-label">{labelCopy.model}</span>
              <input
                id={modelFieldId}
                className="input registry-input"
                type="text"
                value={model}
                onChange={(event) => {
                  setModel(event.target.value);
                  followEffort(provider, event.target.value);
                  setFormError(null);
                }}
                maxLength={128}
                spellCheck={false}
                autoCapitalize="none"
                disabled={saving || isNone}
                placeholder={
                  group.capability === "embedding"
                    ? "text-embedding-3-small"
                    : example.model
                }
              />
              <span className="field-help">
                {group.capability === "embedding"
                  ? t("settings.providers.modelHelpEmbedding")
                  : t("settings.providers.endpoint.modelHelp")}
              </span>
            </label>
          ) : null}

          {isEndpoint ? (
            <EndpointDefaultFields
              fieldId={fieldId}
              choice={choice}
              effort={effort}
              version={modelVersion}
              disabled={saving || isNone}
              onEffortChange={(value) => {
                setEffort(value);
                touch("effort");
                setFormError(null);
              }}
              onVersionChange={(value) => {
                setModelVersion(value);
                setFormError(null);
              }}
            />
          ) : null}

          <label className="field" htmlFor={baseUrlFieldId}>
            <span className="field-label">
              {t("settings.providers.fieldBaseUrl")}
            </span>
            <input
              id={baseUrlFieldId}
              className="input registry-input"
              type="url"
              value={baseUrl}
              onChange={(event) => {
                setBaseUrl(event.target.value);
                touch("baseUrl");
                setFormError(null);
              }}
              maxLength={500}
              spellCheck={false}
              autoCapitalize="none"
              disabled={saving || isNone || provider === "hashing"}
              placeholder={
                defaultBaseUrl ?? example.baseUrl ?? "https://api.example.com/v1"
              }
            />
            <span className="field-help">
              {baseUrlHelpText(defaultBaseUrl, example, t)}
            </span>
          </label>

          {isEndpoint ? (
            <VendorEndpointFields
              fieldId={fieldId}
              provider={provider}
              baseUrl={baseUrl}
              disabled={saving}
              onRegionChange={(url) => {
                setBaseUrl(url);
                touch("baseUrl");
                setFormError(null);
              }}
            />
          ) : null}

          {group.supports_dimension ? (
            <label className="field" htmlFor={dimensionFieldId}>
              <span className="field-label">
                {t("settings.providers.fieldDimension")}
              </span>
              <input
                id={dimensionFieldId}
                className="input registry-input"
                type="number"
                min={16}
                max={4096}
                step={1}
                value={dimension}
                onChange={(event) => {
                  setDimension(event.target.value);
                  setFormError(null);
                }}
                disabled={saving || isNone}
                placeholder={t("settings.providers.providerDefault")}
              />
              <span className="field-help">
                {t("settings.providers.dimensionHelp")}
              </span>
            </label>
          ) : null}

          {supportsMaxOutput ? (
            <label className="field" htmlFor={maxOutputFieldId}>
              <span className="field-label">
                {t("settings.providers.fieldMaxOutputTokens")}
              </span>
              <input
                id={maxOutputFieldId}
                className="input registry-input"
                type="number"
                min={256}
                max={131072}
                step={256}
                value={maxOutput}
                onChange={(event) => {
                  setMaxOutput(event.target.value);
                  touch("maxOutput");
                  setFormError(null);
                }}
                disabled={saving || isNone}
                placeholder={t("settings.providers.providerDefault")}
              />
              <span className="field-help">
                {t("settings.providers.maxOutputTokensHelp")}
              </span>
            </label>
          ) : null}

          {supportsMaxOutput ? (
            <label className="field" htmlFor={visionFieldId}>
              <span className="field-label">
                {t("settings.providers.fieldSupportsVision")}
              </span>
              <select
                id={visionFieldId}
                className="select"
                value={vision}
                onChange={(event) => {
                  setVision(readVisionChoice(event.target.value));
                  setFormError(null);
                }}
                disabled={saving || isNone}
              >
                <option value="auto">
                  {t("settings.providers.visionAuto")}
                </option>
                <option value="yes">{t("settings.providers.visionYes")}</option>
                <option value="no">{t("settings.providers.visionNo")}</option>
              </select>
              <span className="field-help">
                {t("settings.providers.supportsVisionHelp")}
              </span>
            </label>
          ) : null}

          <div className="field registry-form__wide">
            <label className="field-label" htmlFor={keyFieldId}>
              {t("settings.providers.fieldApiKey")}
            </label>
            <input
              id={keyFieldId}
              className="input registry-input"
              type="password"
              value={apiKey}
              onChange={(event) => {
                setApiKey(event.target.value);
                setClearKey(false);
                setFormError(null);
              }}
              placeholder={keyPlaceholder(provider, keyless, keyHint, t)}
              autoComplete="new-password"
              maxLength={500}
              spellCheck={false}
              autoCapitalize="none"
              disabled={keyDisabled}
            />
            <span className="field-help">
              {keyless
                ? t("settings.providers.keyHelpKeyless")
                : t("settings.providers.keyHelp")}
            </span>
          </div>

          {canClearKey ? (
            <div className="registry-form__wide">
              <ProviderFormCheck
                label={t("settings.providers.clearKey")}
                hint={clearKeyHint(isEndpoint, t)}
                checked={clearKey}
                disabled={saving || apiKey.trim().length > 0}
                onChange={setClearKey}
              />
            </div>
          ) : null}

          {storesEndpointText ? (
            <div className="field registry-form__wide">
              <label className="field-label" htmlFor={testPromptFieldId}>
                {t("settings.providers.endpoint.fieldTestPrompt")}
              </label>
              <textarea
                id={testPromptFieldId}
                className="textarea"
                rows={2}
                value={testPrompt}
                onChange={(event) => {
                  setTestPrompt(event.target.value);
                  setFormError(null);
                }}
                maxLength={TEST_PROMPT_MAX}
                placeholder={t("settings.providers.endpoint.testPromptDefault")}
                aria-describedby={testPromptHelpId}
                disabled={saving}
              />
              <span className="field-help" id={testPromptHelpId}>
                {t("settings.providers.endpoint.testPromptHelp")}
              </span>
            </div>
          ) : null}

          <div className="registry-form__wide">
            <ProviderFormCheck
              label={t("settings.providers.activateAfterSave")}
              hint={
                activeLocked
                  ? t("settings.providers.activateHintLocked")
                  : t("settings.providers.activateHint")
              }
              checked={activate}
              disabled={saving || isNone || activeLocked}
              onChange={setActivate}
            />
          </div>
        </div>

        {group.capability === "web_search" ||
        group.capability === "web_fetch" ? (
          <p className="settings-hint">
            {t("settings.providers.webCredentialsNote")}
          </p>
        ) : null}

        {storesEndpointText ? (
          <p className="settings-hint">
            {t("settings.providers.endpoint.saveTestsNotice")}
          </p>
        ) : null}

        {formError ?? error ? (
          <p className="vault-feedback vault-feedback--error" role="alert">
            <Icon name="info" size={14} />
            {formError ?? error}
          </p>
        ) : null}
      </form>
    </ConfirmDialog>
  );
}

function ProviderChainCard({
  group,
  provider,
  position,
  busy,
  onEdit,
  onTest,
  onMakePrimary,
  onRemove,
}: {
  readonly group: ProviderCapabilityReadSchema;
  readonly provider: ProviderReadSchema;
  readonly position: number | null;
  readonly busy: boolean;
  readonly onEdit: (provider: ProviderReadSchema) => void;
  readonly onTest: (provider: ProviderReadSchema) => void;
  readonly onMakePrimary: (provider: ProviderReadSchema) => void;
  readonly onRemove: (provider: ProviderReadSchema) => void;
}) {
  const { t, formatDateTime } = useI18n();
  const keyless = isProviderKeyless(provider, group.keyless_providers);
  const runtimeFallback = position === null;
  const isPrimary = position === 0;
  const summary = providerSummaryParts(
    provider,
    group.supports_model,
    group.supports_dimension,
    t,
  );
  let roleClass = "registry-active is-backup";
  if (runtimeFallback) {
    roleClass = "registry-active is-fallback";
  } else if (isPrimary) {
    roleClass = "registry-active is-primary";
  }

  return (
    <article className={roleClass}>
      <div className="registry-active__head">
        <div className="registry-active__heading">
          <p className="mono-label">
            {runtimeFallback
              ? t("settings.providers.runtimeFallback")
              : chainRoleLabel(position, t)}
          </p>
          <h3 className="registry-active__title">
            {provider.label || providerDisplayName(provider.provider)}
          </h3>
          <p className="registry-active__runtime">
            {summary.map((part, index) => (
              <span key={`${part}-${index}`}>
                {index > 0 ? <span aria-hidden="true">·</span> : null}
                <code>{part}</code>
              </span>
            ))}
          </p>
        </div>
        <div className="registry-active__badges">
          <Badge tone={sourceTone(provider.source)} dot>
            {sourceLabel(provider.source)}
          </Badge>
          <Badge tone={keySourceTone(provider, keyless)} dot>
            {providerKeySourceLabel(provider, keyless)}
          </Badge>
          <Badge tone={providerConfiguredTone(provider)} dot>
            {providerConfiguredLabel(provider)}
          </Badge>
        </div>
      </div>

      <dl className="meta-grid registry-meta">
        <div className="meta-item">
          <dt className="meta-key">{t("settings.providers.metaProvider")}</dt>
          <dd className="meta-value">
            {providerDisplayName(provider.provider)}
          </dd>
        </div>
        {group.supports_model ? (
          <div className="meta-item">
            <dt className="meta-key">{t("settings.providers.metaModel")}</dt>
            <dd className="meta-value">{provider.model ?? "—"}</dd>
          </div>
        ) : null}
        {group.capability === "chat" ? (
          <div className="meta-item">
            <dt className="meta-key">
              {t("settings.providers.endpoint.metaEffort")}
            </dt>
            <dd className="meta-value">
              {provider.reasoning_effort ??
                t("settings.providers.endpoint.effortOmitted")}
            </dd>
          </div>
        ) : null}
        {group.capability === "chat" ? (
          <div className="meta-item">
            <dt className="meta-key">
              {t("settings.providers.endpoint.metaVersion")}
            </dt>
            <dd className="meta-value">{provider.model_version ?? "—"}</dd>
          </div>
        ) : null}
        {group.capability === "chat" && provider.id !== null ? (
          <div className="meta-item">
            <dt className="meta-key">
              {t("settings.providers.endpoint.metaVerified")}
            </dt>
            <dd className="meta-value">
              {provider.verified_at ? (
                <time dateTime={provider.verified_at}>
                  {formatDateTime(provider.verified_at)}
                </time>
              ) : (
                t("settings.providers.endpoint.notVerified")
              )}
            </dd>
          </div>
        ) : null}
        {group.capability === "chat" ? (
          <div className="meta-item">
            <dt className="meta-key">
              {t("settings.providers.metaMaxOutputTokens")}
            </dt>
            <dd className="meta-value">
              {provider.max_output_tokens === null ||
              provider.max_output_tokens === undefined
                ? t("settings.providers.providerDefault")
                : String(provider.max_output_tokens)}
            </dd>
          </div>
        ) : null}
        {group.capability === "chat" ? (
          <div className="meta-item">
            <dt className="meta-key">
              {t("settings.providers.metaSupportsVision")}
            </dt>
            <dd className="meta-value">
              {visionLabel(visionChoice(provider.supports_vision), t)}
            </dd>
          </div>
        ) : null}
        <div className="meta-item">
          <dt className="meta-key">{t("settings.providers.metaBaseUrl")}</dt>
          <dd className="meta-value" title={provider.base_url ?? undefined}>
            {provider.base_url ?? t("settings.providers.providerDefault")}
          </dd>
        </div>
        {group.supports_dimension ? (
          <div className="meta-item">
            <dt className="meta-key">{t("settings.providers.metaDimension")}</dt>
            <dd className="meta-value">
              {provider.dimension === null
                ? t("settings.providers.providerDefault")
                : t("settings.providers.dimension", {
                    dimension: String(provider.dimension),
                  })}
            </dd>
          </div>
        ) : null}
        <div className="meta-item">
          <dt className="meta-key">{t("settings.providers.metaKey")}</dt>
          <dd className="meta-value" title={providerKeyLabel(provider, keyless)}>
            {providerKeyLabel(provider, keyless)}
          </dd>
        </div>
        <div className="meta-item">
          <dt className="meta-key">{t("settings.providers.metaKeySource")}</dt>
          <dd className="meta-value">
            {providerKeySourceLabel(provider, keyless)}
          </dd>
        </div>
        <div className="meta-item">
          <dt className="meta-key">{t("settings.providers.metaConfigured")}</dt>
          <dd className="meta-value">
            {providerConfiguredLabel(provider)}
          </dd>
        </div>
        <div className="meta-item">
          <dt className="meta-key">{t("settings.providers.metaUpdated")}</dt>
          <dd className="meta-value">
            {provider.updated_at ? (
              <time dateTime={provider.updated_at}>
                {formatDateTime(provider.updated_at)}
              </time>
            ) : (
              t("settings.providers.runtimeFallback")
            )}
          </dd>
        </div>
      </dl>

      {runtimeFallback ? (
        <p className="registry-active__note">
          {t("settings.providers.fallbackNote")}
        </p>
      ) : null}

      {position !== null ? (
        <div className="registry-row__actions">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => onTest(provider)}
            disabled={busy}
          >
            <Icon name="spark" size={13} />
            {t("settings.providers.testConnection")}
          </Button>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => onEdit(provider)}
            disabled={busy}
          >
            <Icon name="pencil" size={13} />
            {t("settings.providers.edit")}
          </Button>
          {!isPrimary ? (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => onMakePrimary(provider)}
              disabled={busy}
            >
              <Icon name="arrow-up" size={13} />
              {t("settings.providers.makePrimary")}
            </Button>
          ) : null}
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => onRemove(provider)}
            disabled={busy}
          >
            <Icon name="stop" size={13} />
            {t("settings.providers.removeFromChain")}
          </Button>
        </div>
      ) : null}
    </article>
  );
}

function SavedProviderRow({
  group,
  provider,
  busy,
  onEdit,
  onActivate,
  onRemove,
  onDelete,
  onTest,
}: {
  readonly group: ProviderCapabilityReadSchema;
  readonly provider: ProviderReadSchema;
  readonly busy: boolean;
  readonly onEdit: (provider: ProviderReadSchema) => void;
  readonly onActivate: (provider: ProviderReadSchema) => void;
  readonly onRemove: (provider: ProviderReadSchema) => void;
  readonly onDelete: (provider: ProviderReadSchema) => void;
  readonly onTest: (provider: ProviderReadSchema) => void;
}) {
  const { t, formatDateTime } = useI18n();
  const keyless = isProviderKeyless(provider, group.keyless_providers);
  const summary = providerSummaryParts(
    provider,
    group.supports_model,
    group.supports_dimension,
    t,
  );

  return (
    <article
      className={
        provider.is_active ? "registry-row is-active" : "registry-row"
      }
    >
      <div className="registry-row__main">
        <div className="registry-row__title">
          <span className="registry-row__name">
            {provider.label || providerDisplayName(provider.provider)}
          </span>
          {provider.is_active ? (
            <Badge tone="moss" dot>
              {t("settings.providers.inChain")}
            </Badge>
          ) : (
            <Badge tone="neutral">{t("settings.providers.saved")}</Badge>
          )}
          <Badge tone={providerStateTone(provider)}>
            {providerStateLabel(provider)}
          </Badge>
        </div>
        <p className="registry-row__meta">
          {summary.map((part, index) => (
            <span key={`${part}-${index}`}>
              {index > 0 ? <span aria-hidden="true">·</span> : null}
              <code>{part}</code>
            </span>
          ))}
        </p>
        <p className="registry-row__state">
          <span>{providerKeyLabel(provider, keyless)}</span>
          <span aria-hidden="true">·</span>
          <span>{providerKeySourceLabel(provider, keyless)}</span>
          <span aria-hidden="true">·</span>
          <span>{sourceLabel(provider.source)}</span>
          {provider.updated_at ? (
            <>
              <span aria-hidden="true">·</span>
              <time dateTime={provider.updated_at}>
                {formatDateTime(provider.updated_at)}
              </time>
            </>
          ) : null}
        </p>
      </div>

      {provider.id !== null ? (
        <div className="registry-row__actions">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => onTest(provider)}
            disabled={busy}
          >
            <Icon name="spark" size={13} />
            {t("settings.providers.test")}
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => onEdit(provider)}
            disabled={busy}
          >
            <Icon name="pencil" size={13} />
            {t("settings.providers.edit")}
          </Button>
          {provider.is_active ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => onRemove(provider)}
              disabled={busy}
            >
              <Icon name="stop" size={13} />
              {t("settings.providers.removeFromChain")}
            </Button>
          ) : (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => onActivate(provider)}
              disabled={busy}
            >
              <Icon name="check" size={13} />
              {t("settings.providers.addToChain")}
            </Button>
          )}
          <Button
            type="button"
            variant="danger"
            size="sm"
            onClick={() => onDelete(provider)}
            disabled={busy}
          >
            <Icon name="trash" size={13} />
            {t("settings.providers.delete")}
          </Button>
        </div>
      ) : null}
    </article>
  );
}

function RegistrySection({
  group,
  index,
  busy,
  testState,
  extra,
  onAdd,
  onEdit,
  onActivate,
  onMakePrimary,
  onRemove,
  onDelete,
  onTest,
}: {
  readonly group: ProviderCapabilityReadSchema;
  readonly index: number;
  readonly busy: boolean;
  readonly testState: ProviderTestState | null;
  readonly extra?: ReactNode;
  readonly onAdd: () => void;
  readonly onEdit: (provider: ProviderReadSchema) => void;
  readonly onActivate: (provider: ProviderReadSchema) => void;
  readonly onMakePrimary: (provider: ProviderReadSchema) => void;
  readonly onRemove: (provider: ProviderReadSchema) => void;
  readonly onDelete: (provider: ProviderReadSchema) => void;
  readonly onTest: (provider: ProviderReadSchema) => void;
}) {
  const { t, formatNumber } = useI18n();
  const active = group.active;
  const sectionTest =
    testState && testState.key.startsWith(`${group.capability}:`)
      ? testState
      : null;
  let chainBody: ReactNode;
  if (group.chain.length > 0) {
    chainBody = (
      <div
        className="registry-chain"
        aria-label={t("settings.providers.chainAria", {
          capability: capabilityLabel(group.capability, t),
        })}
      >
        <div className="registry-chain__head">
          <p className="mono-label">
            {group.capability === "chat"
              ? t("settings.providers.endpoint.chainTitle")
              : t("settings.providers.chainTitle")}
          </p>
          <span className="registry-list__count">
            {t("settings.providers.chainCount", {
              count: formatNumber(group.chain.length),
            })}
          </span>
        </div>
        {group.chain.map((provider, position) => (
          <ProviderChainCard
            key={providerRegistryCardKey(group.capability, provider)}
            group={group}
            provider={provider}
            position={position}
            busy={busy}
            onEdit={onEdit}
            onTest={onTest}
            onMakePrimary={onMakePrimary}
            onRemove={onRemove}
          />
        ))}
      </div>
    );
  } else if (active) {
    chainBody = (
      <ProviderChainCard
        group={group}
        provider={active}
        position={null}
        busy={busy}
        onEdit={onEdit}
        onTest={onTest}
        onMakePrimary={onMakePrimary}
        onRemove={onRemove}
      />
    );
  } else {
    chainBody = (
      <p className="registry-empty">
        {t("settings.providers.noProviderState")}
      </p>
    );
  }

  return (
    <section className="registry-section" aria-labelledby={`${group.capability}-title`}>
      <div className="registry-section__head">
        <div className="registry-section__heading">
          <p className="mono-label">
            {String(index).padStart(2, "0")} ·{" "}
            {capabilityLabel(group.capability, t)}
          </p>
          <h3 className="registry-section__title" id={`${group.capability}-title`}>
            {capabilityTitle(group.capability, t)}
          </h3>
          <p className="registry-section__copy">
            {capabilityDescription(group.capability, t)}
          </p>
          <p className="registry-section__copy">
            {t("settings.providers.chainHelp")}
          </p>
        </div>
        <div className="registry-section__actions">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={onAdd}
            disabled={busy}
          >
            <Icon name="plus" size={13} />
            {group.capability === "chat"
              ? t("settings.providers.endpoint.add")
              : t("settings.providers.add")}
          </Button>
        </div>
      </div>

      {chainBody}

      <div className="registry-list">
        <div className="registry-list__head">
          <p className="mono-label">
            {group.capability === "chat"
              ? t("settings.providers.endpoint.savedTitle")
              : t("settings.providers.savedProviders")}
          </p>
          <span className="registry-list__count">
            {t("settings.providers.savedCount", {
              count: formatNumber(group.providers.length),
            })}
          </span>
        </div>
        {group.providers.length === 0 ? (
          <p className="registry-empty">
            {t("settings.providers.noSavedRows")}
          </p>
        ) : (
          group.providers.map((provider) => (
            <SavedProviderRow
              key={providerRegistryCardKey(group.capability, provider)}
              group={group}
              provider={provider}
              busy={busy}
              onEdit={onEdit}
              onActivate={onActivate}
              onRemove={onRemove}
              onDelete={onDelete}
              onTest={onTest}
            />
          ))
        )}
      </div>

      <ProviderTestLog
        title={capabilityTitle(group.capability, t)}
        result={sectionTest?.result ?? null}
        error={sectionTest?.error ?? null}
      />

      {extra}
    </section>
  );
}

function ProviderSectionSkeleton() {
  return (
    <section className="registry-section registry-section--loading" aria-hidden="true">
      <div className="registry-section__head">
        <div className="registry-section__heading">
          <span className="settings-skeleton settings-skeleton--title" />
          <span className="settings-skeleton settings-skeleton--line is-short" />
        </div>
        <span className="settings-skeleton settings-skeleton--badge" />
      </div>
      <span className="settings-skeleton settings-skeleton--field" />
      <span className="settings-skeleton settings-skeleton--line" />
    </section>
  );
}

function ReindexAction({
  enabled,
  pending,
  result,
  error,
  onRequest,
}: {
  readonly enabled: boolean;
  readonly pending: boolean;
  readonly result: EmbeddingReindexSchema | null;
  readonly error: string | null;
  readonly onRequest: () => void;
}) {
  const { t, formatNumber } = useI18n();
  return (
    <div className="registry-reindex">
      <div className="registry-reindex__copy">
        <p className="mono-label">{t("settings.reindex.eyebrow")}</p>
        <p className="registry-reindex__text">
          {t("settings.reindex.providerCopy")}
        </p>
      </div>
      <div className="registry-reindex__actions">
        <Button
          type="button"
          variant="ink"
          size="sm"
          onClick={onRequest}
          disabled={!enabled || pending}
        >
          <Icon name="history" size={13} />
          {pending
            ? t("settings.reindex.reembedding")
            : t("settings.reindex.action")}
        </Button>
      </div>
      {result ? (
        <p className="reindex__result" role="status">
          <Icon name="check" size={14} />
          {t("settings.reindex.resultShort", {
            count: formatNumber(result.reindexed),
            dimension: String(result.dimension),
            ms: formatNumber(result.elapsed_ms),
          })}
        </p>
      ) : null}
      {error ? (
        <p className="vault-feedback vault-feedback--error" role="alert">
          <Icon name="info" size={14} />
          {error}
        </p>
      ) : null}
    </div>
  );
}

function ProviderDialogs({
  editor,
  editorError,
  createPending,
  updatePending,
  deleteTarget,
  deletePending,
  reindexOpen,
  reindexPending,
  onCloseEditor,
  onCreate,
  onUpdate,
  onCloseDelete,
  onConfirmDelete,
  onCloseReindex,
  onConfirmReindex,
}: {
  readonly editor: ProviderEditorState | null;
  readonly editorError: string | null;
  readonly createPending: boolean;
  readonly updatePending: boolean;
  readonly deleteTarget: ProviderReadSchema | null;
  readonly deletePending: boolean;
  readonly reindexOpen: boolean;
  readonly reindexPending: boolean;
  readonly onCloseEditor: () => void;
  readonly onCreate: (
    group: ProviderCapabilityReadSchema,
    draft: ProviderEditorDraft,
  ) => void;
  readonly onUpdate: (
    group: ProviderCapabilityReadSchema,
    providerId: number,
    draft: ProviderEditorDraft,
  ) => void;
  readonly onCloseDelete: () => void;
  readonly onConfirmDelete: (
    capability: Capability,
    providerId: number,
  ) => void;
  readonly onCloseReindex: () => void;
  readonly onConfirmReindex: () => void;
}) {
  const { t } = useI18n();
  return (
    <>
      {editor ? (
        <ProviderEditorDialog
          key={editor.mode === "edit" ? (editor.initial.id ?? "new") : "new"}
          group={editor.group}
          initial={editor.mode === "edit" ? editor.initial : undefined}
          saving={editor.mode === "create" ? createPending : updatePending}
          error={editorError}
          onClose={onCloseEditor}
          onSubmit={(draft) => {
            if (editor.mode === "create") {
              onCreate(editor.group, draft);
              return;
            }
            if (editor.initial.id !== null) {
              onUpdate(editor.group, editor.initial.id, draft);
            }
          }}
        />
      ) : null}

      {deleteTarget ? (
        <ConfirmDialog
          eyebrow={t("settings.providers.deleteDialogEyebrow")}
          title={
            deleteTarget.capability === "chat"
              ? t("settings.providers.endpoint.deleteTitle")
              : t("settings.providers.deleteDialogTitle")
          }
          description={t("settings.providers.deleteDialogDescription", {
            name:
              deleteTarget.label ||
              providerDisplayName(deleteTarget.provider),
            capability: capabilityLabel(deleteTarget.capability, t),
          })}
          onClose={onCloseDelete}
          actions={
            <>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={onCloseDelete}
                disabled={deletePending}
                data-autofocus
              >
                {t("settings.common.cancel")}
              </Button>
              <Button
                type="button"
                variant="danger"
                size="sm"
                onClick={() => {
                  if (deleteTarget.id !== null) {
                    onConfirmDelete(
                      deleteTarget.capability,
                      deleteTarget.id,
                    );
                  }
                }}
                disabled={deletePending}
              >
                {deletePending
                  ? t("settings.providers.deleting")
                  : deleteActionLabel(deleteTarget.capability, t)}
              </Button>
            </>
          }
        >
          <p className="settings-lede">
            {deleteTarget.is_active
              ? t("settings.providers.deleteActiveNote")
              : t("settings.providers.deleteInactiveNote")}
          </p>
          {deleteTarget.capability === "chat" ? (
            <p className="settings-lede">
              {t("settings.providers.endpoint.deleteAssignedNote")}
            </p>
          ) : null}
        </ConfirmDialog>
      ) : null}

      {reindexOpen ? (
        <ConfirmDialog
          eyebrow={t("settings.reindex.dialogEyebrow")}
          title={t("settings.reindex.dialogTitle")}
          description={t("settings.reindex.dialogDescription")}
          onClose={onCloseReindex}
          actions={
            <>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={onCloseReindex}
                disabled={reindexPending}
                data-autofocus
              >
                {t("settings.common.cancel")}
              </Button>
              <Button
                type="button"
                variant="ink"
                size="sm"
                onClick={onConfirmReindex}
                disabled={reindexPending}
              >
                {reindexPending
                  ? t("settings.reindex.reembedding")
                  : t("settings.reindex.start")}
              </Button>
            </>
          }
        >
          <p className="settings-lede">{t("settings.reindex.dialogCopy")}</p>
        </ConfirmDialog>
      ) : null}
    </>
  );
}

/** Four capability slots, their saved rows, and their encrypted key state. */
export function ProviderVaultPanel() {
  const { t, formatNumber } = useI18n();
  const queryClient = useQueryClient();
  const toast = useToast();
  const registryQuery = useGetProviderRegistry({
    query: { staleTime: 30_000 },
  });
  const [editor, setEditor] = useState<ProviderEditorState | null>(null);
  const [editorError, setEditorError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ProviderReadSchema | null>(
    null,
  );
  const [testState, setTestState] = useState<ProviderTestState | null>(null);
  const [reindexOpen, setReindexOpen] = useState(false);
  const [reindexResult, setReindexResult] =
    useState<EmbeddingReindexSchema | null>(null);
  const [reindexError, setReindexError] = useState<string | null>(null);

  const applyRegistry = async (
    data: ProviderRegistryReadSchema,
  ): Promise<void> => {
    queryClient.setQueryData(getGetProviderRegistryQueryKey(), data);
    await invalidateProviderQueries(queryClient);
  };

  const createMutation = useCreateProvider({
    mutation: {
      onMutate: () => setEditorError(null),
      onSuccess: async (data) => {
        await applyRegistry(data);
        setEditor(null);
        toast.success(t("settings.providers.addedToast"));
      },
      onError: (error, variables) => {
        setEditorError(
          chainErrorMessage(
            error,
            variables.capability as Capability,
            t,
          ),
        );
      },
    },
  });

  const updateMutation = useUpdateProvider({
    mutation: {
      onMutate: () => setEditorError(null),
      onSuccess: async (data) => {
        await applyRegistry(data);
        setEditor(null);
        toast.success(t("settings.providers.updatedToast"));
      },
      onError: (error, variables) => {
        setEditorError(
          chainErrorMessage(
            error,
            variables.capability as Capability,
            t,
          ),
        );
      },
    },
  });

  const activateMutation = useActivateProvider({
    mutation: {
      onSuccess: async (data, variables) => {
        await applyRegistry(data);
        toast.success(
          variables.params?.priority === 0
            ? t("settings.providers.madePrimaryToast")
            : t("settings.providers.addedToChainToast"),
        );
      },
      onError: (error, variables) => {
        toast.error(
          chainErrorMessage(
            error,
            variables.capability as Capability,
            t,
          ),
        );
      },
    },
  });

  const deactivateRowMutation = useDeactivateProviderRow({
    mutation: {
      onSuccess: async (data) => {
        await applyRegistry(data);
        toast.success(t("settings.providers.removedFromChainToast"));
      },
      onError: (error) => {
        toast.error(apiErrorMessage(error));
      },
    },
  });

  const deleteMutation = useDeleteProvider({
    mutation: {
      onSuccess: async (data) => {
        await applyRegistry(data);
        setDeleteTarget(null);
        toast.success(t("settings.providers.deletedToast"));
      },
      onError: (error) => {
        toast.error(apiErrorMessage(error));
      },
    },
  });

  const testMutation = useTestProvider({
    mutation: {
      onMutate: (variables) => {
        setTestState({
          key: testTargetKey(variables.capability, variables.providerId),
        });
      },
      onSuccess: (result, variables) => {
        setTestState({
          key: testTargetKey(variables.capability, variables.providerId),
          result,
        });
      },
      onError: (error, variables) => {
        setTestState({
          key: testTargetKey(variables.capability, variables.providerId),
          error: apiErrorMessage(error),
        });
      },
    },
  });

  const reindexMutation = useReindexEmbeddings({
    mutation: {
      onSuccess: async (data) => {
        setReindexResult(data);
        setReindexError(null);
        setReindexOpen(false);
        toast.success(
          t("settings.reindex.toast", {
            count: formatNumber(data.reindexed),
            model: data.model,
          }),
        );
        await invalidateReindexQueries(queryClient);
      },
      onError: (error) => {
        const message = apiErrorMessage(error);
        setReindexError(message);
        setReindexOpen(false);
        toast.error(message);
      },
    },
  });

  const registry = registryQuery.data;
  const orderedGroups = registry
    ? CAPABILITY_ORDER.flatMap((capability) => {
        const group = registry.capabilities.find(
          (item) => item.capability === capability,
        );
        return group ? [group] : [];
      })
    : [];

  const busy =
    createMutation.isPending ||
    updateMutation.isPending ||
    activateMutation.isPending ||
    deactivateRowMutation.isPending ||
    deleteMutation.isPending ||
    testMutation.isPending;

  const openEditor = (next: ProviderEditorState) => {
    setEditorError(null);
    setEditor(next);
  };

  const reindexExtra = (
    <ReindexAction
      enabled={registry?.vector_enabled === true && !busy}
      pending={reindexMutation.isPending}
      result={reindexResult}
      error={reindexError}
      onRequest={() => {
        setReindexError(null);
        setReindexOpen(true);
      }}
    />
  );

  let body: ReactNode;
  if (registryQuery.isPending) {
    body = (
      <div
        className="registry-stack"
        role="status"
        aria-busy="true"
        aria-label={t("settings.providers.loadReadingAria")}
      >
        {CAPABILITY_ORDER.map((capability) => (
          <ProviderSectionSkeleton key={capability} />
        ))}
      </div>
    );
  } else if (registryQuery.isError || !registry) {
    body = (
      <div className="settings-inline-error" role="alert">
        <Icon name="info" size={16} />
        <div>
          <strong>{t("settings.providers.loadErrorTitle")}</strong>
          <p>{apiErrorMessage(registryQuery.error)}</p>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => void registryQuery.refetch()}
            disabled={registryQuery.isFetching}
          >
            <Icon name="ring" size={14} />
            {registryQuery.isFetching
              ? t("core.common.retrying")
              : t("core.common.retry")}
          </Button>
        </div>
      </div>
    );
  } else {
    body = (
      <div className="registry-stack">
        {orderedGroups.map((group, index) => (
          <RegistrySection
            key={group.capability}
            group={group}
            index={index + 1}
            busy={busy}
            testState={testState}
            extra={group.capability === "embedding" ? reindexExtra : undefined}
            onAdd={() => openEditor({ mode: "create", group })}
            onEdit={(provider) =>
              openEditor({ mode: "edit", group, initial: provider })
            }
            onActivate={(provider) => {
              if (provider.id !== null) {
                activateMutation.mutate({
                  capability: group.capability,
                  providerId: provider.id,
                });
              }
            }}
            onMakePrimary={(provider) => {
              if (provider.id !== null) {
                activateMutation.mutate({
                  capability: group.capability,
                  providerId: provider.id,
                  params: { priority: 0 },
                });
              }
            }}
            onRemove={(provider) => {
              if (provider.id !== null) {
                deactivateRowMutation.mutate({
                  capability: group.capability,
                  providerId: provider.id,
                });
              }
            }}
            onDelete={(provider) => setDeleteTarget(provider)}
            onTest={(provider) => {
              if (provider.id !== null) {
                testMutation.mutate({
                  capability: group.capability,
                  providerId: provider.id,
                });
              }
            }}
          />
        ))}
      </div>
    );
  }

  return (
    <>
      <Panel
        title={
          <span className="settings-panel__title">
            <Icon name="database" size={16} />
            {t("settings.providers.title")}
          </span>
        }
        action={
          <div className="settings-panel__badges">
            {registry?.reindex_required ? (
              <Badge tone="ochre" dot>
                {t("settings.providers.reindexRequired")}
              </Badge>
            ) : null}
            <Badge tone={registry?.vector_enabled ? "moss" : "neutral"} dot>
              {vectorBadgeLabel(
                registryQuery.isPending,
                registry?.vector_enabled,
                registryQuery.isError,
                t,
              )}
            </Badge>
          </div>
        }
        className="settings-panel"
      >
        <p className="settings-lede">{t("settings.providers.lede")}</p>

        {body}

        {registry?.reindex_required ? (
          <div className="settings-callout settings-callout--warn" role="status">
            <Icon name="history" size={18} />
            <div>
              <strong>{t("settings.providers.reindexRequired")}</strong>
              <p>{t("settings.providers.reindexRequiredBody")}</p>
            </div>
          </div>
        ) : null}

        <p className="settings-hint">{t("settings.providers.hint")}</p>
      </Panel>

      <ProviderDialogs
        editor={editor}
        editorError={editorError}
        createPending={createMutation.isPending}
        updatePending={updateMutation.isPending}
        deleteTarget={deleteTarget}
        deletePending={deleteMutation.isPending}
        reindexOpen={reindexOpen}
        reindexPending={reindexMutation.isPending}
        onCloseEditor={() => {
          if (!createMutation.isPending && !updateMutation.isPending) {
            setEditor(null);
            setEditorError(null);
          }
        }}
        onCreate={(group, draft) =>
          createMutation.mutate({
            capability: group.capability,
            data: createPayload(draft),
          })
        }
        onUpdate={(group, providerId, draft) =>
          updateMutation.mutate({
            capability: group.capability,
            providerId,
            data: updatePayload(draft),
          })
        }
        onCloseDelete={() => {
          if (!deleteMutation.isPending) {
            setDeleteTarget(null);
          }
        }}
        onConfirmDelete={(capability, providerId) =>
          deleteMutation.mutate({ capability, providerId })
        }
        onCloseReindex={() => {
          if (!reindexMutation.isPending) {
            setReindexOpen(false);
          }
        }}
        onConfirmReindex={() => reindexMutation.mutate()}
      />
    </>
  );
}
