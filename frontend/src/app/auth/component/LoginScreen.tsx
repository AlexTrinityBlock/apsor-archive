import { useEffect, useId, useState, type FormEvent } from "react";

import { Button } from "../../component/Button";
import { GoogleMark } from "../../component/GoogleMark";
import { Icon } from "../../component/Icon";
import {
  getStartGoogleSignInUrl,
  useGetGoogleSignInStatus,
} from "../../generated-apis-types/connectors/connectors";
import { useI18n } from "../../i18n";
import { useAuth } from "../AuthProvider";
import {
  clearGoogleRedirect,
  googleRedirectKey,
  readGoogleRedirect,
} from "../google-redirect";
import { AuthFrame } from "./AuthFrame";

/**
 * "Sign in with Google", offered only when root has set Google up. It is a
 * browser navigation, never a fetch: the backend answers with a redirect to
 * Google, and Google's callback sets the session cookie.
 */
function GoogleSignIn({ disabled }: { readonly disabled: boolean }) {
  const { t } = useI18n();
  const status = useGetGoogleSignInStatus({ query: { retry: false, staleTime: 60_000 } });
  const [opening, setOpening] = useState(false);
  if (status.data?.enabled !== true) {
    return null;
  }
  return (
    <div className="auth-google">
      <div className="auth-divider" role="separator">
        <span>{t("connectors.signIn.or")}</span>
      </div>
      <button
        type="button"
        className="auth-google__button"
        disabled={disabled || opening}
        onClick={() => {
          setOpening(true);
          window.location.assign(getStartGoogleSignInUrl());
        }}
      >
        <GoogleMark size={18} />
        <span>{opening ? t("connectors.signIn.opening") : t("connectors.signIn.button")}</span>
      </button>
    </div>
  );
}

/** Sign-in form for any account in the private archive. */
export function LoginScreen() {
  const { t } = useI18n();
  const { login, isSubmitting, error } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const usernameId = useId();
  const passwordId = useId();
  // A notice Google's callback left in the URL, read once and then removed.
  const [googleNotice] = useState(() => readGoogleRedirect(window.location.search));

  useEffect(() => {
    clearGoogleRedirect();
  }, []);

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void login({ username: username.trim(), password });
  };

  return (
    <AuthFrame
      title={t("core.auth.login.title")}
      footer={<p>{t("core.auth.login.footer")}</p>}
    >
      <form className="auth-form" onSubmit={handleSubmit}>
        <div className="field">
          <label className="field-label" htmlFor={usernameId}>
            {t("core.auth.login.username")}
          </label>
          <input
            className="input"
            id={usernameId}
            name="username"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            required
            disabled={isSubmitting}
          />
        </div>

        <div className="field">
          <label className="field-label" htmlFor={passwordId}>
            {t("core.auth.login.credentialLabel")}
          </label>
          <div className="auth-password">
            <input
              className="input"
              id={passwordId}
              name="password"
              type={showPassword ? "text" : "password"}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete="current-password"
              required
              disabled={isSubmitting}
            />
            <button
              type="button"
              className="auth-password__toggle"
              onClick={() => setShowPassword((current) => !current)}
              aria-label={
                showPassword
                  ? t("core.auth.login.hidePassword")
                  : t("core.auth.login.showPassword")
              }
              aria-pressed={showPassword}
              aria-controls={passwordId}
              disabled={isSubmitting}
            >
              {showPassword
                ? t("core.auth.login.hide")
                : t("core.auth.login.show")}
            </button>
          </div>
        </div>

        {googleNotice && !error ? (
          <p className="auth-error" role="alert">
            <Icon name="info" size={16} />
            {t(googleRedirectKey(googleNotice))}
          </p>
        ) : null}

        {error ? (
          <p className="auth-error" role="alert">
            <Icon name="info" size={16} />
            {error}
          </p>
        ) : null}

        <Button type="submit" variant="primary" size="lg" block disabled={isSubmitting}>
          {isSubmitting
            ? t("core.auth.login.submitting")
            : t("core.auth.login.submit")}
          {!isSubmitting ? <Icon name="arrow-right" size={17} /> : null}
        </Button>
      </form>
      <GoogleSignIn disabled={isSubmitting} />
    </AuthFrame>
  );
}
