import { Outlet } from "react-router-dom";

import { Button } from "../component/Button";
import { Loader } from "../component/Loader";
import { BrandMark } from "../component/BrandMark";
import { TreeRings } from "../component/TreeRings";
import { useI18n } from "../i18n";
import { useAuth } from "./AuthProvider";
import { resolveAuthGateView } from "./auth-gate-view";
import { ChangePasswordScreen } from "./component/ChangePasswordScreen";
import { LoginScreen } from "./component/LoginScreen";
import { SetupScreen } from "./component/SetupScreen";
import "./auth.css";

function AuthLoading() {
  const { t } = useI18n();

  return (
    <main className="auth-loading" aria-busy="true">
      <div className="auth-loading__rings" aria-hidden="true">
        <TreeRings variant="quiet" />
      </div>
      <span className="brand-seal brand-seal--image auth-loading__mark" aria-hidden="true">
        <BrandMark size={58} />
      </span>
      <p className="eyebrow">{t("core.auth.loadingEyebrow")}</p>
      <Loader size={38} label={t("core.auth.loadingLabel")} />
      <p>{t("core.auth.opening")}</p>
    </main>
  );
}

function AuthLoadError({
  message,
  onRetry,
}: {
  readonly message: string;
  readonly onRetry: () => void;
}) {
  const { t } = useI18n();

  return (
    <main className="auth-loading auth-loading--error" role="alert">
      <div className="auth-loading__rings" aria-hidden="true">
        <TreeRings variant="quiet" />
      </div>
      <span className="brand-seal brand-seal--image auth-loading__mark" aria-hidden="true">
        <BrandMark size={58} />
      </span>
      <p className="eyebrow">{t("core.auth.loadErrorEyebrow")}</p>
      <h1>{t("core.auth.loadErrorTitle")}</h1>
      <p>{message}</p>
      <Button variant="primary" onClick={onRetry}>
        {t("core.auth.tryAgain")}
      </Button>
    </main>
  );
}

/**
 * The gate around every archive route. Setup is only possible before the first
 * root exists; an invalid cookie lands on sign-in, and a temporary-password
 * session cannot reach any content surface until it chooses a new password.
 */
export function AuthGate() {
  const auth = useAuth();

  switch (resolveAuthGateView(auth)) {
    case "loading":
      return <AuthLoading />;
    case "error":
      return <AuthLoadError message={auth.loadError ?? ""} onRetry={auth.retry} />;
    case "setup":
      return <SetupScreen />;
    case "login":
      return <LoginScreen />;
    case "change-password":
      return <ChangePasswordScreen />;
    case "app":
      return <Outlet />;
  }
}
