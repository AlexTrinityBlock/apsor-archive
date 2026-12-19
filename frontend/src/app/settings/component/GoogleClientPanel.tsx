import { ButtonLink } from "../../component/Button";
import { GoogleMark } from "../../component/GoogleMark";
import { Icon } from "../../component/Icon";
import { Panel } from "../../component/Panel";
import { QueryState } from "../../component/QueryState";
import { useGetGoogleClient } from "../../generated-apis-types/connectors/connectors";
import { useI18n } from "../../i18n";

/**
 * Root's pointer to the Google OAuth client. The client is global config, so
 * it is listed here with the other root settings, but it is set up and
 * edited in one place: the wizard on the Connectors page's Google card.
 */
export function GoogleClientPanel() {
  const { t } = useI18n();
  const query = useGetGoogleClient();
  const client = query.data;
  let state = t("connectors.client.notConfigured");
  if (client?.configured) {
    state = client.enabled ? t("connectors.client.on") : t("connectors.client.off");
  }
  return (
    <Panel eyebrow={t("core.settingsNav.google")} title={t("connectors.client.title")}>
      <QueryState loading={query.isPending} error={query.error}>
        <div className="settings-google">
          <p className="settings-google__intro">{t("connectors.client.settingsDescription")}</p>
          <dl className="settings-google__facts">
            <div>
              <dt>{t("connectors.client.state")}</dt>
              <dd>{state}</dd>
            </div>
            {client?.configured && client.client_id ? (
              <div>
                <dt>{t("connectors.client.clientId")}</dt>
                <dd>
                  <code>{client.client_id}</code>
                </dd>
              </div>
            ) : null}
          </dl>
          <ButtonLink
            to={client?.configured ? "/connectors" : "/connectors?setup=google"}
            variant={client?.configured ? "secondary" : "primary"}
            size="sm"
            className="settings-google__action"
          >
            <GoogleMark size={14} />
            {client?.configured
              ? t("connectors.client.settingsLink")
              : t("connectors.google.setUp")}
            <Icon name="arrow-right" size={14} />
          </ButtonLink>
        </div>
      </QueryState>
    </Panel>
  );
}
