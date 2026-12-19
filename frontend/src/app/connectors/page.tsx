import { useEffect, useState } from "react";

import { clearGoogleRedirect, readGoogleRedirect } from "../auth/google-redirect";
import { useAuth } from "../auth/AuthProvider";
import { PageHeader } from "../component/PageHeader";
import { QueryState } from "../component/QueryState";
import {
  useGetGoogleClient,
  useListConnectors,
} from "../generated-apis-types/connectors/connectors";
import type { GoogleClientSchema } from "../generated-apis-types/schemas";
import { useI18n } from "../i18n";
import { GoogleCard } from "./component/GoogleCard";
import { GoogleSetupWizard } from "./component/GoogleSetupWizard";
import { RedirectNotice } from "./component/RedirectNotice";
import "./connectors.css";

/** `?setup=google` opens root's wizard (the Settings tab links here). */
function readSetupRequest(): boolean {
  const params = new URLSearchParams(window.location.search);
  return params.get("setup") === "google";
}

function clearSetupRequest(): void {
  const { pathname, search, hash } = window.location;
  const params = new URLSearchParams(search);
  if (!params.has("setup")) return;
  params.delete("setup");
  const rest = params.toString();
  const query = rest ? "?" + rest : "";
  window.history.replaceState(window.history.state, "", pathname + query + hash);
}

type WizardMode = "closed" | "setup" | "edit";

/** The open wizard: one the reader opened, else one the URL asked for. */
function wizardMode(
  opened: WizardMode,
  requested: boolean,
  client: GoogleClientSchema | undefined,
): WizardMode {
  if (opened !== "closed" || !requested || client === undefined) {
    return opened;
  }
  return client.configured ? "edit" : "setup";
}

/**
 * Connectors: the outside accounts this archive account has linked, one card
 * per provider (Google for now). Root also manages the deployment's Google
 * OAuth client from the Google card, through the setup wizard.
 */
export function ConnectorsPage() {
  const { t } = useI18n();
  const { isRoot } = useAuth();
  const list = useListConnectors();
  const client = useGetGoogleClient({ query: { enabled: isRoot } });
  // The callback's notice is read once, then removed from the address bar.
  const [notice, setNotice] = useState(() => readGoogleRedirect(window.location.search));
  const [setupRequested, setSetupRequested] = useState(readSetupRequest);
  const [opened, setOpened] = useState<WizardMode>("closed");

  useEffect(() => {
    clearGoogleRedirect();
    clearSetupRequest();
  }, []);

  // `?setup=google` opens the wizard once root's client is known.
  const wizard = wizardMode(opened, setupRequested && isRoot, client.data);
  const setWizard = (mode: WizardMode) => {
    setSetupRequested(false);
    setOpened(mode);
  };

  return (
    <div className="content-container connectors-page">
      <PageHeader
        eyebrow={t("connectors.page.eyebrow")}
        title={t("connectors.page.title")}
        description={t("connectors.page.description")}
      />
      {notice ? <RedirectNotice notice={notice} onDismiss={() => setNotice(null)} /> : null}
      <QueryState
        loading={list.isPending || (isRoot && client.isPending)}
        error={list.error ?? (isRoot ? client.error : null)}
        loadingLabel={t("connectors.page.loading")}
      >
        <ul className="connectors-list" aria-label={t("connectors.page.listLabel")}>
          <li>
            <GoogleCard
              list={list.data}
              client={isRoot ? client.data : undefined}
              onSetUp={() => setWizard("setup")}
              onEditClient={() => setWizard("edit")}
            />
          </li>
        </ul>
      </QueryState>
      {wizard !== "closed" ? (
        <GoogleSetupWizard
          client={wizard === "edit" ? client.data : undefined}
          onClose={() => setWizard("closed")}
        />
      ) : null}
    </div>
  );
}
