import { useId, type CSSProperties } from "react";

import { useI18n } from "../../i18n";
import {
  COMPACTION_BUDGET_MAX,
  COMPACTION_BUDGET_MIN,
  COMPACTION_BUDGET_STEP,
  COMPACTION_SHARE_MAX,
  COMPACTION_SHARE_MIN,
  COMPACTION_SHARE_STEP,
  splitCompactionBudget,
} from "./compaction-budget";

interface CompactionBudgetFieldProps {
  /** Draft total budget in characters (a string, like every runtime draft). */
  readonly budget: string;
  /** Draft share of the budget, in percent, kept for the latest request. */
  readonly share: string;
  readonly defaultBudget: number;
  readonly defaultShare: number;
  readonly disabled: boolean;
  readonly budgetError: string | undefined;
  readonly shareError: string | undefined;
  readonly onBudgetChange: (value: string) => void;
  readonly onShareChange: (value: string) => void;
}

function sliderValue(raw: string, fallback: number, min: number, max: number) {
  const parsed = Number(raw);
  if (raw.trim().length === 0 || !Number.isFinite(parsed)) {
    return fallback;
  }
  return Math.min(max, Math.max(min, parsed));
}

/**
 * Two sliders for the compaction summary: its total size and the share kept
 * word for word for the person's latest message. The resulting character
 * counts are shown live in plain language.
 */
export function CompactionBudgetField({
  budget,
  share,
  defaultBudget,
  defaultShare,
  disabled,
  budgetError,
  shareError,
  onBudgetChange,
  onShareChange,
}: CompactionBudgetFieldProps) {
  const { t, formatNumber } = useI18n();
  const budgetId = useId();
  const shareId = useId();
  const summaryId = useId();

  const budgetValue = sliderValue(
    budget,
    defaultBudget,
    COMPACTION_BUDGET_MIN,
    COMPACTION_BUDGET_MAX,
  );
  const shareValue = sliderValue(
    share,
    defaultShare,
    COMPACTION_SHARE_MIN,
    COMPACTION_SHARE_MAX,
  );
  const split = splitCompactionBudget(budgetValue, shareValue);
  const meterStyle = {
    "--compaction-latest": `${(split.latest / budgetValue) * 100}%`,
    "--compaction-requests": `${(split.requests / budgetValue) * 100}%`,
  } as CSSProperties;

  return (
    <div className="runtime-field runtime-field--wide compaction-budget">
      <div className="compaction-budget__row">
        <div className="runtime-field__label">
          <label htmlFor={budgetId}>{t("settings.agent.compactionBudgetLabel")}</label>
          <output className="compaction-budget__value" htmlFor={budgetId}>
            {t("settings.agent.compactionBudgetValue", {
              chars: formatNumber(budgetValue),
            })}
          </output>
        </div>
        <input
          id={budgetId}
          className="compaction-budget__slider"
          type="range"
          min={COMPACTION_BUDGET_MIN}
          max={COMPACTION_BUDGET_MAX}
          step={COMPACTION_BUDGET_STEP}
          value={budgetValue}
          disabled={disabled}
          aria-describedby={summaryId}
          aria-valuetext={t("settings.agent.compactionBudgetValue", {
            chars: formatNumber(budgetValue),
          })}
          aria-invalid={budgetError ? true : undefined}
          onChange={(event) => onBudgetChange(event.currentTarget.value)}
        />
        <span className="runtime-field__hint">
          {t("settings.agent.compactionBudgetHint", {
            min: formatNumber(COMPACTION_BUDGET_MIN),
            max: formatNumber(COMPACTION_BUDGET_MAX),
            default: formatNumber(defaultBudget),
          })}
        </span>
        {budgetError ? (
          <span className="runtime-field__error">{budgetError}</span>
        ) : null}
      </div>

      <div className="compaction-budget__row">
        <div className="runtime-field__label">
          <label htmlFor={shareId}>{t("settings.agent.compactionShareLabel")}</label>
          <output className="compaction-budget__value" htmlFor={shareId}>
            {t("settings.agent.compactionShareValue", {
              percent: formatNumber(shareValue),
              chars: formatNumber(split.latest),
            })}
          </output>
        </div>
        <input
          id={shareId}
          className="compaction-budget__slider"
          type="range"
          min={COMPACTION_SHARE_MIN}
          max={COMPACTION_SHARE_MAX}
          step={COMPACTION_SHARE_STEP}
          value={shareValue}
          disabled={disabled}
          aria-describedby={summaryId}
          aria-valuetext={t("settings.agent.compactionShareValue", {
            percent: formatNumber(shareValue),
            chars: formatNumber(split.latest),
          })}
          aria-invalid={shareError ? true : undefined}
          onChange={(event) => onShareChange(event.currentTarget.value)}
        />
        <span className="runtime-field__hint">
          {t("settings.agent.compactionShareHint", {
            min: formatNumber(COMPACTION_SHARE_MIN),
            max: formatNumber(COMPACTION_SHARE_MAX),
            default: formatNumber(defaultShare),
          })}
        </span>
        {shareError ? (
          <span className="runtime-field__error">{shareError}</span>
        ) : null}
      </div>

      <div className="compaction-budget__meter" style={meterStyle} aria-hidden="true">
        <span className="compaction-budget__part compaction-budget__part--latest" />
        <span className="compaction-budget__part compaction-budget__part--requests" />
        <span className="compaction-budget__part compaction-budget__part--summary" />
      </div>
      <p className="compaction-budget__summary" id={summaryId} aria-live="polite">
        {t("settings.agent.compactionBudgetSummary", {
          latest: formatNumber(split.latest),
          requests: formatNumber(split.requests),
          summary: formatNumber(split.summary),
        })}
      </p>
    </div>
  );
}
