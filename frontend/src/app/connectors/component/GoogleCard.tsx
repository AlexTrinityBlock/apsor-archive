import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError } from "../../../apis/fetch-client";
import { useAuth } from "../../auth/AuthProvider";
import { Button } from "../../component/Button";
import { ConfirmDialog } from "../../component/ConfirmDialog";
import { GoogleMark } from "../../component/GoogleMark";
import { Icon, type IconName } from "../../component/Icon";
import { useToast } from "../../component/Toast";
import {
  getGetGoogleClientQueryKey,
  getGetGoogleSignInStatusQueryKey,
  getListConnectorsQueryKey,
  useDeleteGoogleClient,
  useDisconnectGoogle,
  useStartGoogleLink,
} from "../../generated-apis-types/connectors/connectors";
import type {
  ConnectorConnectionSchema,
  ConnectorListSchema,
  GoogleClientSchema,
} from "../../generated-apis-types/schemas";
import { useI18n, type TranslationKey } from "../../i18n";
import {
  actionErrorKey,
  clientTurnedOff,
  connectionErrorKey,
  googleCardState,
  googleConnection,
  needsContactsReconnect,
} from "../google-setup";

interface GoogleCardProps {
  readonly list: ConnectorListSchema | undefined;
  /** Root's view of the OAuth client; undefined for everyone else. */
  readonly client: GoogleClientSchema | undefined;
  readonly onSetUp: () => void;
  readonly onEditClient: () => void;
}

function errorCode(error: unknown): string | null {
  return error instanceof ApiError ? error.code : null;
}

/**
 * The Google provider card. It is in one of four states (not set up, ready to
 * connect, connected, needs reconnecting); root also sees the OAuth client
 * underneath, with Edit and Remove.
 */
export function GoogleCard({ list, client, onSetUp, onEditClient }: GoogleCardProps) {
  const { t } = useI18n();
  const { isRoot } = useAuth();
  const state = googleCardState(list);
  const connection = googleConnection(list);
  return (
    <article className="connector-card" aria-labelledby="connector-google-title">
      <header className="connector-card__head">
        <span className="connector-card__logo" role="img" aria-label={t("connectors.google.logoLabel")}>
          <GoogleMark size={26} />
        </span>
        <div className="connector-card__heading">
          <h2 id="connector-google-title">{t("connectors.google.name")}</h2>
          <p>{t("connectors.google.summary")}</p>
        </div>
        {connection ? <StatusPill status={connection.status} /> : null}
      </header>

      <div className="connector-card__body">
        {state === "unconfigured" ? (
          <Unconfigured isRoot={isRoot} client={client} onSetUp={onSetUp} />
        ) : null}
        {state === "ready" ? <Ready /> : null}
        {connection !== null ? (
          <Linked connection={connection} configured={list?.google_configured === true} />
        ) : null}
      </div>

      {isRoot && client?.configured ? (
        <ClientSection client={client} onEdit={onEditClient} />
      ) : null}
    </article>
  );
}

function StatusPill({ status }: { readonly status: ConnectorConnectionSchema["status"] }) {
  const { t } = useI18n();
  const ok = status === "active";
  return (
    <span className={`connector-status connector-status--${ok ? "ok" : "error"}`}>
      <span className="connector-status__dot" aria-hidden="true" />
      {ok ? t("connectors.google.statusActive") : t("connectors.google.statusError")}
    </span>
  );
}

function Unconfigured({
  isRoot,
  client,
  onSetUp,
}: {
  readonly isRoot: boolean;
  readonly client: GoogleClientSchema | undefined;
  readonly onSetUp: () => void;
}) {
  const { t } = useI18n();
  if (!isRoot) {
    return (
      <p className="connector-card__note">
        <Icon name="info" size={15} />
        {t("connectors.google.notConfiguredUser")}
      </p>
    );
  }
  if (clientTurnedOff(client)) {
    return (
      <p className="connector-card__note">
        <Icon name="info" size={15} />
        {t("connectors.google.turnedOffRoot")}
      </p>
    );
  }
  return (
    <div className="connector-card__row">
      <p className="connector-card__note">{t("connectors.google.notConfiguredRoot")}</p>
      <Button variant="primary" size="sm" onClick={onSetUp}>
        {t("connectors.google.setUp")}
        <Icon name="arrow-right" size={14} />
      </Button>
    </div>
  );
}

const PERMISSIONS: ReadonlyArray<{ readonly icon: IconName; readonly key: TranslationKey }> = [
  { icon: "check", key: "connectors.google.permissionRead" },
  { icon: "lock", key: "connectors.google.permissionAsk" },
  { icon: "key", key: "connectors.google.permissionSignIn" },
];

/** Starts linking: the backend answers with Google's consent URL. */
function useConnect() {
  const { t } = useI18n();
  const toast = useToast();
  const start = useStartGoogleLink();
  const [opening, setOpening] = useState(false);
  const connect = async () => {
    setOpening(true);
    try {
      const { authorization_url: url } = await start.mutateAsync();
      window.location.assign(url);
    } catch (error) {
      setOpening(false);
      toast.error(t(actionErrorKey(errorCode(error))));
    }
  };
  return { connect, opening };
}

function Permissions() {
  const { t } = useI18n();
  return (
    <div className="connector-card__permissions">
      <p className="connector-card__label">{t("connectors.google.permissionsTitle")}</p>
      <ul>
        {PERMISSIONS.map((item) => (
          <li key={item.key}>
            <Icon name={item.icon} size={15} />
            <span>{t(item.key)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Ready() {
  const { t } = useI18n();
  const { connect, opening } = useConnect();
  return (
    <>
      <Permissions />
      <div className="connector-card__actions">
        <Button variant="primary" onClick={() => void connect()} disabled={opening}>
          <GoogleMark size={16} />
          {opening ? t("connectors.google.opening") : t("connectors.google.connect")}
        </Button>
      </div>
    </>
  );
}

function Linked({
  connection,
  configured,
}: {
  readonly connection: ConnectorConnectionSchema;
  readonly configured: boolean;
}) {
  const { t, formatDate, formatDateTime } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const disconnect = useDisconnectGoogle();
  const { connect, opening } = useConnect();
  const [confirming, setConfirming] = useState(false);
  const broken = connection.status === "error";
  const contactsMissing = needsContactsReconnect(connection);

  const confirmDisconnect = async () => {
    try {
      await disconnect.mutateAsync();
      await queryClient.invalidateQueries({ queryKey: getListConnectorsQueryKey() });
      setConfirming(false);
      toast.success(t("connectors.google.disconnected"));
    } catch (error) {
      toast.error(t(actionErrorKey(errorCode(error))));
    }
  };

  return (
    <>
      <dl className="connector-card__facts">
        <div>
          <dt>{t("connectors.google.accountLabel")}</dt>
          <dd>
            <span className="connector-card__account">{connection.account_label}</span>
            <time
              className="connector-card__since"
              dateTime={connection.connected_at}
              title={formatDateTime(connection.connected_at)}
            >
              {t("connectors.google.connectedOn", { date: formatDate(connection.connected_at) })}
            </time>
          </dd>
        </div>
        <div>
          <dt>{t("connectors.google.servicesLabel")}</dt>
          <dd className="connector-card__services">
            <ServiceTick label={t("connectors.google.gmail")} on={connection.gmail_enabled} />
            <ServiceTick label={t("connectors.google.calendar")} on={connection.calendar_enabled} />
            <ServiceTick label={t("connectors.google.contacts")} on={connection.contacts_enabled} />
          </dd>
        </div>
      </dl>
      {broken ? (
        <p className="connector-card__problem" role="status">
          <Icon name="info" size={15} />
          <span>
            <strong>{t("connectors.google.reasonLabel")}</strong>
            {t(connectionErrorKey(connection.last_error_code))}
          </span>
        </p>
      ) : null}
      {contactsMissing ? (
        <p className="connector-card__note" role="status">
          <Icon name="info" size={15} />
          {t("connectors.google.contactsMissing")}
        </p>
      ) : null}
      {!configured ? (
        <p className="connector-card__note">
          <Icon name="info" size={15} />
          {t("connectors.google.turnedOffLinked")}
        </p>
      ) : null}
      <div className="connector-card__actions">
        {(broken || contactsMissing) && configured ? (
          <Button variant="primary" onClick={() => void connect()} disabled={opening}>
            <GoogleMark size={16} />
            {opening ? t("connectors.google.opening") : t("connectors.google.reconnect")}
          </Button>
        ) : null}
        <Button variant="secondary" onClick={() => setConfirming(true)}>
          {t("connectors.google.disconnect")}
        </Button>
      </div>
      {confirming ? (
        <ConfirmDialog
          eyebrow={t("connectors.google.disconnectDialog.eyebrow")}
          title={t("connectors.google.disconnectDialog.title")}
          description={t("connectors.google.disconnectDialog.body", {
            account: connection.account_label,
          })}
          onClose={() => {
            if (!disconnect.isPending) setConfirming(false);
          }}
          actions={
            <>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => setConfirming(false)}
                disabled={disconnect.isPending}
              >
                {t("connectors.google.disconnectDialog.cancel")}
              </Button>
              <Button
                variant="danger"
                size="sm"
                onClick={() => void confirmDisconnect()}
                disabled={disconnect.isPending}
              >
                {disconnect.isPending
                  ? t("connectors.google.disconnectDialog.working")
                  : t("connectors.google.disconnectDialog.confirm")}
              </Button>
            </>
          }
        >
          {null}
        </ConfirmDialog>
      ) : null}
    </>
  );
}

function ServiceTick({ label, on }: { readonly label: string; readonly on: boolean }) {
  const { t } = useI18n();
  return (
    <span
      className={`connector-tick${on ? " is-on" : ""}`}
      aria-label={
        on
          ? t("connectors.google.granted", { service: label })
          : t("connectors.google.notGranted", { service: label })
      }
    >
      <Icon name={on ? "check" : "minus"} size={14} />
      <span aria-hidden="true">{label}</span>
    </span>
  );
}

/** Root's management entry for the deployment's OAuth client. */
function ClientSection({
  client,
  onEdit,
}: {
  readonly client: GoogleClientSchema;
  readonly onEdit: () => void;
}) {
  const { t, formatRelative, formatDateTime } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const remove = useDeleteGoogleClient();
  const [confirming, setConfirming] = useState(false);

  const confirmRemove = async () => {
    try {
      await remove.mutateAsync();
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: getGetGoogleClientQueryKey() }),
        queryClient.invalidateQueries({ queryKey: getListConnectorsQueryKey() }),
        queryClient.invalidateQueries({ queryKey: getGetGoogleSignInStatusQueryKey() }),
      ]);
      setConfirming(false);
      toast.success(t("connectors.client.removed"));
    } catch (error) {
      toast.error(t(actionErrorKey(errorCode(error))));
    }
  };

  return (
    <section className="connector-client" aria-labelledby="connector-google-client">
      <div className="connector-client__head">
        <div>
          <h3 id="connector-google-client">{t("connectors.client.title")}</h3>
          <p>{t("connectors.client.description")}</p>
        </div>
        <div className="connector-client__actions">
          <Button variant="secondary" size="sm" onClick={onEdit}>
            <Icon name="pencil" size={14} />
            {t("connectors.client.edit")}
          </Button>
          <Button variant="ghost" size="sm" onClick={() => setConfirming(true)}>
            {t("connectors.client.remove")}
          </Button>
        </div>
      </div>
      <dl className="connector-client__facts">
        <div>
          <dt>{t("connectors.client.clientId")}</dt>
          <dd>
            <code>{client.client_id}</code>
          </dd>
        </div>
        <div>
          <dt>{t("connectors.client.state")}</dt>
          <dd>
            <span className={`connector-status connector-status--${client.enabled ? "ok" : "off"}`}>
              <span className="connector-status__dot" aria-hidden="true" />
              {client.enabled ? t("connectors.client.on") : t("connectors.client.off")}
            </span>
            <span className="connector-client__checked">
              {client.verified_at ? (
                <time dateTime={client.verified_at} title={formatDateTime(client.verified_at)}>
                  {t("connectors.client.checked", { time: formatRelative(client.verified_at) })}
                </time>
              ) : (
                t("connectors.client.neverChecked")
              )}
            </span>
          </dd>
        </div>
      </dl>
      {confirming ? (
        <ConfirmDialog
          eyebrow={t("connectors.client.removeDialog.eyebrow")}
          title={t("connectors.client.removeDialog.title")}
          description={t("connectors.client.removeDialog.body")}
          onClose={() => {
            if (!remove.isPending) setConfirming(false);
          }}
          actions={
            <>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => setConfirming(false)}
                disabled={remove.isPending}
              >
                {t("connectors.client.removeDialog.cancel")}
              </Button>
              <Button
                variant="danger"
                size="sm"
                onClick={() => void confirmRemove()}
                disabled={remove.isPending}
              >
                {remove.isPending
                  ? t("connectors.client.removeDialog.working")
                  : t("connectors.client.removeDialog.confirm")}
              </Button>
            </>
          }
        >
          {null}
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
