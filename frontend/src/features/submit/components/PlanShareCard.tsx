"use client";

import { cliLabel } from "@/features/local-runtime";
import { formatDate, lastMeasuredAt, usePlanCalibration } from "@/features/plan-calibration";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { Info, WarningCircle } from "@/shared/ui/icons";
import { Segmented } from "@/shared/ui/segmented";

import {
  MODEL_LIMIT_PREFIX,
  type PlanLimit,
  type PlanShare,
  type PlanShareOver,
} from "../lib/plan-share";
import type { WizardV2Context } from "../lib/wizard-v2";
import { StepCard } from "./blackbox/shared";

type PlanShareContext = Pick<
  WizardV2Context,
  "planShares" | "setPlanShares" | "planRemainders" | "planShareUncapped" | "setPlanShareUncapped"
>;

/** The name of one plan limit, for example "Claude weekly plan" or "Claude Opus weekly limit". */
export function planLimitLabel({ cli, limit }: PlanLimit): string {
  return limit.startsWith(MODEL_LIMIT_PREFIX)
    ? formatMsg("submit.budget.plan_share.model", {
        cli: cliLabel(cli),
        model: limit.slice(MODEL_LIMIT_PREFIX.length),
      })
    : formatMsg("submit.budget.plan_share.weekly", { cli: cliLabel(cli) });
}

/** Why Continue holds while a plan share is above what its limit has left. */
export function planShareOverMessage(over: PlanShareOver): string {
  return formatMsg("submit.budget.plan_share.error.above_remainder", {
    name: planLimitLabel(over),
    percent: String(over.percent),
    remaining: String(Math.floor(over.remaining)),
  });
}

/**
 * The budget of a This Mac run: the share of each CLI plan limit the run may
 * use, as an absolute percent of that limit. Beside each share sits what the
 * limit has left, from the CLI's own reading; a limit with no reading shows
 * no remainder and holds nothing. Other sessions on the same plan also use
 * it, so the share is an estimate, and the card says so.
 */
export function PlanShareCard({ w }: { w: PlanShareContext }) {
  const { planShares, setPlanShares, planRemainders, planShareUncapped, setPlanShareUncapped } = w;
  const measuredOn = formatDate(lastMeasuredAt(usePlanCalibration().state?.rates ?? []), getActiveIntlLocale());
  const setPercent = (share: PlanShare, percent: number) =>
    setPlanShares(
      planShares.map((item) =>
        item.cli === share.cli && item.limit === share.limit ? { ...item, percent } : item,
      ),
    );

  return (
    <StepCard
      title={msg("submit.budget.plan_share.title")}
      trailing={
        <Segmented<"limit" | "uncapped">
          size="sm"
          label={msg("submit.budget.plan_share.title")}
          value={planShareUncapped ? "uncapped" : "limit"}
          onChange={(value) => setPlanShareUncapped(value === "uncapped")}
          options={[
            { value: "limit", label: msg("submit.budget.plan_share.mode.limit") },
            {
              value: "uncapped",
              label: msg("submit.budget.plan_share.mode.uncapped"),
              tip: msg("submit.budget.plan_share.uncapped_tip"),
            },
          ]}
        />
      }
    >
      {!planShareUncapped && planShares.length === 0 && (
        <p className="text-xs leading-relaxed text-muted-foreground" dir="auto">
          {msg("submit.budget.plan_share.no_plans")}
        </p>
      )}
      {!planShareUncapped && planShares.length > 0 && (
        <div className="space-y-4">
          {planShares.map((share) => {
            const id = `plan-share-${share.cli}-${share.limit.replace(/[^a-zA-Z0-9]+/g, "-")}`;
            const name = planLimitLabel(share);
            const use = formatMsg("submit.budget.plan_share.use", {
              percent: String(share.percent),
            });
            const remaining = planRemainders.find(
              (item) => item.cli === share.cli && item.limit === share.limit,
            )?.remaining_percent;
            const over = remaining != null && share.percent > remaining;
            return (
              <div key={`${share.cli}:${share.limit}`} className="space-y-1.5">
                <div className="flex items-baseline justify-between gap-3">
                  <label htmlFor={id} className="text-sm font-medium" dir="auto">
                    {name}
                  </label>
                  {remaining != null && (
                    <span className="text-xs tabular-nums text-muted-foreground" dir="auto">
                      {formatMsg("submit.budget.plan_share.remaining", {
                        percent: String(Math.floor(remaining)),
                      })}
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-3">
                  <input
                    id={id}
                    type="range"
                    min={1}
                    max={100}
                    step={1}
                    value={share.percent}
                    onChange={(event) => setPercent(share, Number(event.target.value))}
                    aria-valuetext={use}
                    aria-invalid={over ? true : undefined}
                    aria-describedby={over ? `${id}-error` : undefined}
                    className="h-1 min-w-0 flex-1 cursor-pointer accent-[var(--primary)]"
                  />
                  <bdi className="w-10 shrink-0 text-end text-sm tabular-nums">
                    {share.percent}%
                  </bdi>
                </div>
                <p
                  id={over ? `${id}-error` : undefined}
                  aria-live="polite"
                  className={cn(
                    "flex items-start gap-1.5 text-xs leading-snug",
                    over ? "text-destructive" : "text-muted-foreground",
                  )}
                  dir="auto"
                >
                  {over && <WarningCircle className="mt-px size-3.5 shrink-0" aria-hidden="true" />}
                  {over ? planShareOverMessage({ ...share, remaining }) : use}
                </p>
              </div>
            );
          })}
          <p
            className="flex items-start gap-1.5 text-xs leading-relaxed text-muted-foreground"
            dir="auto"
          >
            <Info className="mt-px size-3.5 shrink-0" aria-hidden="true" />
            {msg("submit.budget.plan_share.estimate_note")}
          </p>
          <p className="text-xs leading-relaxed text-muted-foreground" dir="auto">
            {measuredOn ? msg("planCalibration.measuredOn", { date: measuredOn }) : msg("planCalibration.none")}
          </p>
        </div>
      )}
    </StepCard>
  );
}
