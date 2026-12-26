import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { Panel } from "../../component/Panel";
import { useGetMyModelAssignment } from "../../generated-apis-types";
import type {
  ModelAssignmentSchema,
  ModelPricingSchema,
  MyModelAssignmentSchema,
} from "../../generated-apis-types/schemas";
import {
  useApiErrorMessage,
  useI18n,
  type TranslationKey,
} from "../../i18n";

const WARNING_KEYS: Readonly<Record<string, TranslationKey>> = {
  unknown_model: "core.settings.model.warningUnknownModel",
  provider_family_mismatch: "core.settings.model.warningFamilyMismatch",
  threshold_above_window: "core.settings.model.warningThresholdAboveWindow",
  long_prompt_step: "core.settings.model.warningLongPromptStep",
  aux_inherited_from_primary: "core.settings.model.warningAuxInherited",
  schedule_inherited_from_primary: "core.settings.model.warningScheduleInherited",
  backup_unusable: "core.settings.model.warningBackupUnusable",
};

const DEGRADED_KEYS: Readonly<Record<string, TranslationKey>> = {
  no_active_provider: "core.settings.model.degradedNoProvider",
  provider_inactive: "core.settings.model.degradedProviderInactive",
  aux_no_active_provider: "core.settings.model.degradedAuxNoProvider",
  invalid_threshold: "core.settings.model.degradedInvalidThreshold",
};

function pricingLabel(
  pricing: ModelPricingSchema | null,
  t: (key: TranslationKey, vars?: Record<string, string>) => string,
): string {
  if (pricing === null) {
    return t("core.settings.model.pricingUnpriced");
  }
  return t("core.settings.model.pricing", {
    input: String(pricing.input),
    output: String(pricing.output),
  });
}

type Slot = "primary" | "schedule" | "auxiliary";

interface AssignmentSlotProps {
  readonly slot: Slot;
  readonly assignment: ModelAssignmentSchema;
}

const SLOT_TITLES: Readonly<Record<Slot, TranslationKey>> = {
  primary: "core.settings.model.primary",
  schedule: "core.settings.model.schedule",
  auxiliary: "core.settings.model.auxiliary",
};

/** The read-only facts of one slot; an inherited slot shows the primary's label. */
function slotFacts(slot: Slot, assignment: ModelAssignmentSchema) {
  switch (slot) {
    case "primary":
      return {
        inherited: false,
        label: assignment.chat_provider_label,
        provider: assignment.effective_chat_provider,
        model: assignment.effective_chat_model,
        effort: assignment.effective_chat_effort,
        tier: assignment.chat_tier,
        pricing: assignment.chat_pricing,
        backupModel: assignment.effective_chat_backup_model,
        backupLabel: assignment.chat_backup_provider_label,
        priced: true,
      };
    case "schedule":
      return {
        inherited: assignment.schedule_inherited,
        label:
          assignment.schedule_provider_label ??
          (assignment.schedule_inherited ? assignment.chat_provider_label : null),
        provider: assignment.effective_schedule_provider,
        model: assignment.effective_schedule_model,
        effort: assignment.effective_schedule_effort,
        // The assignment prices only the primary and auxiliary models; an
        // inherited schedule slot runs the primary's.
        tier: assignment.schedule_inherited ? assignment.chat_tier : null,
        pricing: assignment.schedule_inherited ? assignment.chat_pricing : null,
        backupModel: assignment.effective_schedule_backup_model,
        backupLabel:
          assignment.schedule_backup_provider_label ??
          (assignment.schedule_backup_inherited
            ? assignment.chat_backup_provider_label
            : null),
        priced: assignment.schedule_inherited,
      };
    case "auxiliary":
      return {
        inherited: assignment.aux_inherited,
        label:
          assignment.aux_provider_label ??
          (assignment.aux_inherited ? assignment.chat_provider_label : null),
        provider: assignment.effective_aux_provider,
        model: assignment.effective_aux_model,
        effort: assignment.effective_aux_effort,
        tier: assignment.aux_tier,
        pricing: assignment.aux_pricing,
        backupModel: assignment.effective_aux_backup_model,
        backupLabel:
          assignment.aux_backup_provider_label ??
          assignment.chat_backup_provider_label,
        priced: true,
      };
  }
}

/** One read-only endpoint slot: label, model, effort, tier, and price. */
function AssignmentSlot({ slot, assignment }: AssignmentSlotProps) {
  const { t } = useI18n();
  const {
    inherited,
    label,
    provider,
    model,
    effort,
    tier,
    pricing,
    backupModel,
    backupLabel,
    priced,
  } = slotFacts(slot, assignment);

  return (
    <section className="model-settings__slot">
      <header className="model-settings__slot-head">
        <h3>{t(SLOT_TITLES[slot])}</h3>
        {priced ? (
          <Badge tone={tier === null ? "ochre" : "moss"}>
            {tier ?? t("core.settings.model.tierUnpriced")}
          </Badge>
        ) : null}
        {inherited ? (
          <Badge tone="neutral">{t("core.settings.model.inherited")}</Badge>
        ) : null}
      </header>
      <dl className="meta-grid">
        <div className="meta-item">
          <dt className="meta-key">{t("core.settings.model.endpoint")}</dt>
          <dd className="meta-value">
            {label ?? t("core.settings.model.noEndpoint")}
          </dd>
        </div>
        <div className="meta-item">
          <dt className="meta-key">{t("core.settings.model.provider")}</dt>
          <dd className="meta-value">
            <code>{provider}</code>
          </dd>
        </div>
        <div className="meta-item">
          <dt className="meta-key">{t("core.settings.model.model")}</dt>
          <dd className="meta-value">
            <code>{model ?? "—"}</code>
          </dd>
        </div>
        <div className="meta-item">
          <dt className="meta-key">{t("core.settings.model.effort")}</dt>
          <dd className="meta-value">
            {effort ?? t("core.settings.model.effortEmpty")}
          </dd>
        </div>
        {priced ? (
          <div className="meta-item">
            <dt className="meta-key">{t("core.settings.model.price")}</dt>
            <dd className="meta-value">{pricingLabel(pricing, t)}</dd>
          </div>
        ) : null}
        <div className="meta-item">
          <dt className="meta-key">{t("core.settings.model.backupEndpoint")}</dt>
          <dd className="meta-value">
            {backupModel === null
              ? t("core.settings.model.backupNone")
              : (backupLabel ?? t("core.settings.model.noEndpoint"))}
          </dd>
        </div>
        {backupModel === null ? null : (
          <div className="meta-item">
            <dt className="meta-key">{t("core.settings.model.backupModel")}</dt>
            <dd className="meta-value">
              <code>{backupModel}</code>
            </dd>
          </div>
        )}
      </dl>
    </section>
  );
}

/** The endpoints this account may choose for a conversation or a schedule. */
function SelectableEndpoints({
  assignment,
}: {
  readonly assignment: MyModelAssignmentSchema;
}) {
  const { t } = useI18n();
  const assigned = new Set(
    [
      assignment.chat_provider_config_id,
      assignment.chat_backup_provider_config_id,
      assignment.schedule_provider_config_id,
      assignment.schedule_backup_provider_config_id,
      assignment.aux_provider_config_id,
      assignment.aux_backup_provider_config_id,
    ].filter((id): id is number => id !== null),
  );
  const extra = assignment.selectable_endpoints.some(
    (endpoint) => !assigned.has(endpoint.id),
  );
  return (
    <section
      className="model-settings__selectable"
      aria-labelledby="model-settings-selectable-title"
    >
      <h3 id="model-settings-selectable-title">
        {t("core.settings.model.selectableTitle")}
      </h3>
      {assignment.selectable_endpoints.length > 0 ? (
        <ul>
          {assignment.selectable_endpoints.map((endpoint) => (
            <li key={endpoint.id}>
              {endpoint.label} · <code>{endpoint.model}</code>
            </li>
          ))}
        </ul>
      ) : null}
      <p className="settings-hint">
        {extra
          ? t("core.settings.model.selectableHint")
          : t("core.settings.model.selectableNone")}
      </p>
    </section>
  );
}

/**
 * Read-only view of the signed-in account's model assignment.
 *
 * Every role sees the same facts: the two endpoints, their effective model and
 * effort, the advisory tier, and the effective context budget. There are no
 * controls; assignment stays with root on the Accounts page.
 */
export function ModelSettingsPanel() {
  const { t, formatDateTime, formatNumber } = useI18n();
  const apiErrorMessage = useApiErrorMessage();
  const query = useGetMyModelAssignment({ query: { staleTime: 60_000 } });

  if (query.isPending) {
    return (
      <Panel
        title={
          <span className="settings-panel__title">
            <Icon name="spark" size={16} />
            {t("core.settings.model.title")}
          </span>
        }
        className="settings-panel model-settings-panel"
      >
        <div
          className="runtime-loading"
          role="status"
          aria-busy="true"
          aria-label={t("core.settings.model.loadReadingAria")}
        >
          <span className="settings-skeleton settings-skeleton--line" />
          <span className="settings-skeleton settings-skeleton--line is-short" />
          <span className="settings-skeleton settings-skeleton--field" />
          <span className="settings-skeleton settings-skeleton--field" />
        </div>
      </Panel>
    );
  }

  if (query.isError || !query.data) {
    return (
      <Panel
        title={
          <span className="settings-panel__title">
            <Icon name="spark" size={16} />
            {t("core.settings.model.title")}
          </span>
        }
        className="settings-panel model-settings-panel"
      >
        <div className="settings-inline-error" role="alert">
          <Icon name="info" size={16} />
          <div>
            <strong>{t("core.settings.model.loadErrorTitle")}</strong>
            <p>{apiErrorMessage(query.error)}</p>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => void query.refetch()}
              disabled={query.isFetching}
            >
              <Icon name="ring" size={14} />
              {query.isFetching
                ? t("core.common.retrying")
                : t("core.common.retry")}
            </Button>
          </div>
        </div>
      </Panel>
    );
  }

  const assignment = query.data;
  const unassigned = assignment.source === "unassigned";

  return (
    <Panel
      title={
        <span className="settings-panel__title">
          <Icon name="spark" size={16} />
          {t("core.settings.model.title")}
        </span>
      }
      action={
        <Badge tone={unassigned ? "ochre" : "moss"} dot>
          {unassigned
            ? t("core.settings.model.unassignedBadge")
            : t("core.settings.model.adminNote")}
        </Badge>
      }
      className="settings-panel model-settings-panel"
    >
      <p className="settings-lede">{t("core.settings.model.lede")}</p>

      {assignment.degraded_reason ? (
        <p className="model-settings__degraded" role="status">
          <Icon name="info" size={14} />
          {DEGRADED_KEYS[assignment.degraded_reason]
            ? t(DEGRADED_KEYS[assignment.degraded_reason])
            : t("core.settings.model.degradedUnknown", {
                reason: assignment.degraded_reason,
              })}
        </p>
      ) : null}

      {unassigned ? (
        <div className="model-settings__unassigned">
          <strong>{t("core.settings.model.unassigned")}</strong>
          <p>{t("core.settings.model.unassignedHint")}</p>
        </div>
      ) : (
        <div className="model-settings__slots">
          <AssignmentSlot slot="primary" assignment={assignment} />
          <AssignmentSlot slot="schedule" assignment={assignment} />
          <AssignmentSlot slot="auxiliary" assignment={assignment} />
        </div>
      )}

      {unassigned ? null : <SelectableEndpoints assignment={assignment} />}

      <section
        className="model-settings__budget"
        aria-label={t("core.settings.model.budgetTitle")}
      >
        <h3>{t("core.settings.model.budgetTitle")}</h3>
        <dl className="meta-grid">
          <div className="meta-item">
            <dt className="meta-key">
              {t("core.settings.model.budgetThreshold")}
            </dt>
            <dd className="meta-value">
              {assignment.effective_compaction_threshold_tokens === null
                ? t("core.settings.model.deploymentDefault")
                : formatNumber(
                    assignment.effective_compaction_threshold_tokens,
                  )}
            </dd>
          </div>
        </dl>
        {assignment.effective_compaction_threshold_tokens === null ? (
          <p className="settings-hint">
            {t("core.settings.model.budgetDefaultHint")}
          </p>
        ) : null}
      </section>

      {assignment.warnings.length > 0 ? (
        <section
          className="model-settings__warnings"
          aria-label={t("core.settings.model.warningsTitle")}
        >
          <h3>{t("core.settings.model.warningsTitle")}</h3>
          <ul>
            {assignment.warnings.map((warning) => (
              <li key={warning}>
                {WARNING_KEYS[warning]
                  ? t(WARNING_KEYS[warning])
                  : warning}
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {unassigned ? null : (
        <p className="settings-hint">
          {t("core.settings.model.adminNote")}{" "}
          {t("core.settings.model.updated")}{" "}
          <time dateTime={assignment.updated_at}>
            {formatDateTime(assignment.updated_at)}
          </time>
        </p>
      )}
    </Panel>
  );
}
