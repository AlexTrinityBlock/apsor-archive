import { useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent, type ReactNode } from "react";

import { ApiError } from "../../../apis/fetch-client";
import { Button } from "../../component/Button";
import { ConfirmDialog } from "../../component/ConfirmDialog";
import { CopyButton } from "../../component/CopyButton";
import { Icon } from "../../component/Icon";
import { SwitchField } from "../../component/SwitchField";
import { useToast } from "../../component/Toast";
import {
  getGetGoogleClientQueryKey,
  getGetGoogleSignInStatusQueryKey,
  getListConnectorsQueryKey,
  useSaveGoogleClient,
} from "../../generated-apis-types/connectors/connectors";
import type { GoogleClientSchema } from "../../generated-apis-types/schemas";
import { useI18n, type TranslationKey } from "../../i18n";
import {
  actionErrorKey,
  GOOGLE_CONSOLE_LINKS,
  GOOGLE_SCOPES,
  googleRedirectUri,
  isPlausibleClientId,
  needsHttps,
} from "../google-setup";

const STEPS = [
  { id: "project", labelKey: "connectors.wizard.steps.project" },
  { id: "consent", labelKey: "connectors.wizard.steps.consent" },
  { id: "client", labelKey: "connectors.wizard.steps.client" },
  { id: "credentials", labelKey: "connectors.wizard.steps.credentials" },
] as const satisfies ReadonlyArray<{ readonly id: string; readonly labelKey: TranslationKey }>;

const LAST_STEP = STEPS.length - 1;

interface GoogleSetupWizardProps {
  /** The stored client when editing; undefined for a first setup. */
  readonly client: GoogleClientSchema | undefined;
  readonly onClose: () => void;
}

/**
 * Root's four-step Google setup: the Cloud project and APIs, the consent
 * screen, the OAuth client, then the client ID and secret. Each Console step
 * deep-links to the page it describes; the last step saves only after the
 * backend's credential test passes. Editing opens on the last step.
 */
export function GoogleSetupWizard({ client, onClose }: GoogleSetupWizardProps) {
  const { t } = useI18n();
  const editing = client?.configured === true;
  const [step, setStep] = useState(editing ? LAST_STEP : 0);
  const [saving, setSaving] = useState(false);
  const blocked = needsHttps(window.location.protocol, window.location.hostname);
  const redirectUri = googleRedirectUri(window.location.origin);
  const formId = useId();

  const dismiss = () => {
    if (!saving) onClose();
  };

  return (
    <ConfirmDialog
      size="md"
      eyebrow={editing ? t("connectors.wizard.eyebrowEdit") : t("connectors.wizard.eyebrowSetup")}
      title={t("connectors.wizard.title")}
      onClose={dismiss}
      actions={
        <div className="google-wizard__actions">
          {step === 0 ? (
            <Button variant="ghost" size="sm" onClick={dismiss} disabled={saving}>
              {t("connectors.wizard.cancel")}
            </Button>
          ) : (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setStep(step - 1)}
              disabled={saving}
            >
              {t("connectors.wizard.back")}
            </Button>
          )}
          {step < LAST_STEP ? (
            <Button
              key="next"
              variant="primary"
              size="sm"
              onClick={() => setStep(step + 1)}
              disabled={step === 2 && blocked}
            >
              {t("connectors.wizard.next")}
              <Icon name="arrow-right" size={14} />
            </Button>
          ) : (
            // A distinct key keeps the Next click from landing on a submit
            // button that React would otherwise reuse in the same place.
            <Button
              key="save"
              variant="primary"
              size="sm"
              type="submit"
              form={formId}
              disabled={saving || blocked}
            >
              {saving ? t("connectors.wizard.credentials.saving") : t("connectors.wizard.credentials.save")}
            </Button>
          )}
        </div>
      }
    >
      <div className="google-wizard">
        <Stepper step={step} onSelect={saving ? undefined : setStep} />
        <p className="google-wizard__progress" aria-live="polite">
          {t("connectors.wizard.progress", { current: step + 1, total: STEPS.length })}
        </p>
        {step === 0 ? <ProjectStep /> : null}
        {step === 1 ? <ConsentStep /> : null}
        {step === 2 ? <ClientStep redirectUri={redirectUri} blocked={blocked} /> : null}
        {step === 3 ? (
          <CredentialsStep
            formId={formId}
            client={client}
            redirectUri={redirectUri}
            blocked={blocked}
            onSaving={setSaving}
            onSaved={onClose}
          />
        ) : null}
      </div>
    </ConfirmDialog>
  );
}

function Stepper({
  step,
  onSelect,
}: {
  readonly step: number;
  readonly onSelect: ((index: number) => void) | undefined;
}) {
  const { t } = useI18n();
  return (
    <ol className="google-wizard__steps" aria-label={t("connectors.wizard.stepsLabel")}>
      {STEPS.map((item, index) => {
        let state = "todo";
        if (index < step) state = "done";
        if (index === step) state = "current";
        return (
          <li key={item.id} className={`google-wizard__step is-${state}`}>
            <button
              type="button"
              onClick={() => onSelect?.(index)}
              disabled={onSelect === undefined}
              aria-current={index === step ? "step" : undefined}
            >
              <span className="google-wizard__step-number" aria-hidden="true">
                {index < step ? <Icon name="check" size={12} /> : index + 1}
              </span>
              <span className="google-wizard__step-label">{t(item.labelKey)}</span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

/** A Cloud Console deep link that opens in a new tab. */
function ConsoleLink({ href, children }: { readonly href: string; readonly children: ReactNode }) {
  const { t } = useI18n();
  return (
    <a
      className="google-wizard__link"
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      title={t("connectors.wizard.openInConsole")}
    >
      {children}
      <Icon name="arrow-up-right" size={13} />
    </a>
  );
}

function StepHeading({ title, intro }: { readonly title: string; readonly intro: string }) {
  return (
    <>
      <h3 className="google-wizard__heading">{title}</h3>
      <p className="google-wizard__intro">{intro}</p>
    </>
  );
}

function ProjectStep() {
  const { t } = useI18n();
  return (
    <section className="google-wizard__panel">
      <StepHeading
        title={t("connectors.wizard.project.heading")}
        intro={t("connectors.wizard.project.intro")}
      />
      <div className="google-wizard__item">
        <ConsoleLink href={GOOGLE_CONSOLE_LINKS.createProject}>
          {t("connectors.wizard.project.create")}
        </ConsoleLink>
        <p className="field-help">{t("connectors.wizard.project.createHint")}</p>
      </div>
      <p className="google-wizard__text">{t("connectors.wizard.project.apis")}</p>
      <ul className="google-wizard__links">
        <li>
          <ConsoleLink href={GOOGLE_CONSOLE_LINKS.gmailApi}>
            {t("connectors.wizard.project.gmailApi")}
          </ConsoleLink>
        </li>
        <li>
          <ConsoleLink href={GOOGLE_CONSOLE_LINKS.calendarApi}>
            {t("connectors.wizard.project.calendarApi")}
          </ConsoleLink>
        </li>
        <li>
          <ConsoleLink href={GOOGLE_CONSOLE_LINKS.peopleApi}>
            {t("connectors.wizard.project.peopleApi")}
          </ConsoleLink>
        </li>
      </ul>
      <p className="field-help">{t("connectors.wizard.project.apisHint")}</p>
    </section>
  );
}

function ConsentStep() {
  const { t } = useI18n();
  return (
    <section className="google-wizard__panel">
      <StepHeading
        title={t("connectors.wizard.consent.heading")}
        intro={t("connectors.wizard.consent.intro")}
      />
      <div className="google-wizard__item">
        <ConsoleLink href={GOOGLE_CONSOLE_LINKS.branding}>
          {t("connectors.wizard.consent.open")}
        </ConsoleLink>
      </div>
      <div className="google-wizard__item">
        <p className="google-wizard__text">{t("connectors.wizard.consent.audience")}</p>
        <ConsoleLink href={GOOGLE_CONSOLE_LINKS.audience}>
          {t("connectors.wizard.consent.openAudience")}
        </ConsoleLink>
      </div>
      <div className="google-wizard__item">
        <p className="google-wizard__text">{t("connectors.wizard.consent.scopes")}</p>
        <ul className="google-wizard__copies">
          {GOOGLE_SCOPES.map((scope) => (
            <li key={scope} className="google-wizard__copy-row">
              <code>{scope}</code>
              <CopyButton
                value={scope}
                iconOnly
                label={t("connectors.wizard.consent.copyScope", { scope })}
              />
            </li>
          ))}
        </ul>
        <ConsoleLink href={GOOGLE_CONSOLE_LINKS.dataAccess}>
          {t("connectors.wizard.consent.openScopes")}
        </ConsoleLink>
      </div>
      <div className="google-wizard__callout google-wizard__callout--warn" role="note">
        <Icon name="clock" size={16} />
        <div>
          <p className="google-wizard__callout-title">
            {t("connectors.wizard.consent.publishTitle")}
          </p>
          <p>{t("connectors.wizard.consent.publishBody")}</p>
        </div>
      </div>
      <p className="field-help">{t("connectors.wizard.consent.unverified")}</p>
    </section>
  );
}

function HttpsBlock() {
  const { t } = useI18n();
  return (
    <div className="google-wizard__callout google-wizard__callout--error" role="alert">
      <Icon name="lock" size={16} />
      <div>
        <p className="google-wizard__callout-title">{t("connectors.wizard.client.httpsTitle")}</p>
        <p>{t("connectors.wizard.client.httpsBody", { origin: window.location.origin })}</p>
      </div>
    </div>
  );
}

function RedirectUriRow({ redirectUri }: { readonly redirectUri: string }) {
  const { t } = useI18n();
  return (
    <div className="google-wizard__copy-row">
      <code>{redirectUri}</code>
      <CopyButton value={redirectUri} iconOnly label={t("connectors.wizard.client.copyRedirect")} />
    </div>
  );
}

function ClientStep({
  redirectUri,
  blocked,
}: {
  readonly redirectUri: string;
  readonly blocked: boolean;
}) {
  const { t } = useI18n();
  return (
    <section className="google-wizard__panel">
      <StepHeading
        title={t("connectors.wizard.client.heading")}
        intro={t("connectors.wizard.client.intro")}
      />
      {blocked ? <HttpsBlock /> : null}
      <div className="google-wizard__item">
        <ConsoleLink href={GOOGLE_CONSOLE_LINKS.clients}>
          {t("connectors.wizard.client.open")}
        </ConsoleLink>
      </div>
      <p className="google-wizard__text">{t("connectors.wizard.client.type")}</p>
      <div className="google-wizard__item">
        <p className="google-wizard__text">{t("connectors.wizard.client.redirect")}</p>
        <RedirectUriRow redirectUri={redirectUri} />
      </div>
      <p className="google-wizard__text">{t("connectors.wizard.client.after")}</p>
    </section>
  );
}

function CredentialsStep({
  formId,
  client,
  redirectUri,
  blocked,
  onSaving,
  onSaved,
}: {
  readonly formId: string;
  readonly client: GoogleClientSchema | undefined;
  readonly redirectUri: string;
  readonly blocked: boolean;
  readonly onSaving: (saving: boolean) => void;
  readonly onSaved: () => void;
}) {
  const { t } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const save = useSaveGoogleClient();
  const ids = useId();
  const editing = client?.configured === true;
  const [clientId, setClientId] = useState(client?.client_id ?? "");
  const [secret, setSecret] = useState("");
  const [enabled, setEnabled] = useState(client?.enabled ?? true);
  const [error, setError] = useState<TranslationKey | null>(null);
  const trimmedId = clientId.trim();
  const idInvalid = trimmedId.length > 0 && !isPlausibleClientId(trimmedId);
  const savedRedirect = client?.redirect_uri ?? null;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (blocked || save.isPending) return;
    if (!trimmedId || idInvalid) {
      setError("connectors.wizard.credentials.clientIdInvalid");
      return;
    }
    if (!editing && !secret.trim()) {
      setError("connectors.errors.google_client_secret_required");
      return;
    }
    setError(null);
    onSaving(true);
    try {
      const saved = await save.mutateAsync({
        data: {
          client_id: trimmedId,
          client_secret: secret.trim() || null,
          redirect_uri: redirectUri,
          enabled,
        },
      });
      queryClient.setQueryData(getGetGoogleClientQueryKey(), saved);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: getListConnectorsQueryKey() }),
        queryClient.invalidateQueries({ queryKey: getGetGoogleSignInStatusQueryKey() }),
      ]);
      setSecret("");
      toast.success(
        editing ? t("connectors.wizard.credentials.updated") : t("connectors.wizard.credentials.saved"),
      );
      onSaving(false);
      onSaved();
    } catch (caught) {
      onSaving(false);
      setError(actionErrorKey(caught instanceof ApiError ? caught.code : null));
    }
  };

  return (
    <section className="google-wizard__panel">
      <StepHeading
        title={t("connectors.wizard.credentials.heading")}
        intro={t("connectors.wizard.credentials.intro")}
      />
      {blocked ? <HttpsBlock /> : null}
      <form id={formId} className="google-wizard__form" onSubmit={(event) => void submit(event)}>
        <div className="field">
          <label className="field-label" htmlFor={`${ids}-id`}>
            {t("connectors.wizard.credentials.clientId")}
          </label>
          <input
            id={`${ids}-id`}
            className="input"
            value={clientId}
            onChange={(event) => setClientId(event.target.value)}
            autoComplete="off"
            spellCheck={false}
            required
            data-autofocus
            aria-invalid={idInvalid || undefined}
            aria-describedby={`${ids}-id-help`}
            disabled={save.isPending}
          />
          <span className={idInvalid ? "field-error" : "field-help"} id={`${ids}-id-help`}>
            {idInvalid
              ? t("connectors.wizard.credentials.clientIdInvalid")
              : t("connectors.wizard.credentials.clientIdHint")}
          </span>
        </div>
        <div className="field">
          <label className="field-label" htmlFor={`${ids}-secret`}>
            {t("connectors.wizard.credentials.secret")}
          </label>
          <input
            id={`${ids}-secret`}
            className="input"
            type="password"
            value={secret}
            onChange={(event) => setSecret(event.target.value)}
            autoComplete="new-password"
            spellCheck={false}
            required={!editing}
            placeholder={editing ? "••••••••" : undefined}
            aria-describedby={`${ids}-secret-help`}
            disabled={save.isPending}
          />
          <span className="field-help" id={`${ids}-secret-help`}>
            {editing
              ? t("connectors.wizard.credentials.secretKeep")
              : t("connectors.wizard.credentials.secretHint")}
          </span>
        </div>
        <div className="field">
          <span className="field-label">{t("connectors.wizard.credentials.redirect")}</span>
          <RedirectUriRow redirectUri={redirectUri} />
          {savedRedirect && savedRedirect !== redirectUri ? (
            <span className="field-help">
              {t("connectors.wizard.credentials.redirectChanged", { saved: savedRedirect })}
            </span>
          ) : null}
        </div>
        <SwitchField
          label={t("connectors.wizard.credentials.enabled")}
          hint={t("connectors.wizard.credentials.enabledHint")}
          checked={enabled}
          disabled={save.isPending}
          onChange={setEnabled}
        />
        {save.isPending ? (
          <p className="google-wizard__testing" role="status">
            <span className="google-wizard__spinner" aria-hidden="true" />
            {t("connectors.wizard.credentials.saving")}
          </p>
        ) : null}
        {error ? (
          <p className="google-wizard__callout google-wizard__callout--error" role="alert">
            <Icon name="info" size={16} />
            <span>{t(error)}</span>
          </p>
        ) : null}
      </form>
    </section>
  );
}
