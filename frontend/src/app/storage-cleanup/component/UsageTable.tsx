import { Badge } from "../../component/Badge";
import type { StorageAccountUsageSchema } from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import { formatBytes } from "../../../lib/format";

/**
 * Per-account reclaimable storage: counts and sizes only. On a phone each row
 * becomes a stacked card, labelled by its column header through `data-label`.
 */
export function UsageTable({
  accounts,
}: {
  readonly accounts: readonly StorageAccountUsageSchema[];
}) {
  const { t, formatNumber } = useI18n();
  return (
    <table className="cleanup-table">
      <caption className="visually-hidden">{t("trash.admin.table.caption")}</caption>
      <thead>
        <tr>
          <th scope="col">{t("trash.admin.table.account")}</th>
          <th scope="col" className="cleanup-table__num">
            {t("trash.admin.table.basket")}
          </th>
          <th scope="col" className="cleanup-table__num">
            {t("trash.admin.table.versions")}
          </th>
        </tr>
      </thead>
      <tbody>
        {accounts.map((account) => (
          <tr key={account.user_id}>
            <th scope="row" className="cleanup-table__account">
              <span className="cleanup-table__name">{account.display_name}</span>
              <span className="cleanup-table__username">@{account.username}</span>
              {account.role === "root" ? (
                <Badge tone="ink">{t("trash.admin.table.rootBadge")}</Badge>
              ) : null}
              {account.is_active ? null : (
                <Badge tone="ochre">{t("trash.admin.table.disabledBadge")}</Badge>
              )}
            </th>
            <td className="cleanup-table__num" data-label={t("trash.admin.table.basket")}>
              <span>
                {t("trash.admin.table.basketValue", {
                  count: formatNumber(account.basket_entries),
                  files: formatNumber(account.basket_files),
                })}
              </span>
              <span className="cleanup-table__size">{formatBytes(account.basket_bytes)}</span>
            </td>
            <td className="cleanup-table__num" data-label={t("trash.admin.table.versions")}>
              <span>
                {t("trash.admin.table.versionsValue", {
                  count: formatNumber(account.old_versions),
                })}
              </span>
              <span className="cleanup-table__size">
                {formatBytes(account.old_version_bytes)}
              </span>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
