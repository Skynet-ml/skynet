"use client";

import { ProgressBar } from "@/shared/ui/progress-bar";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { isLocalMode } from "@/shared/lib/runtime-env";
import type { OptimizationSummaryResponse } from "@/shared/types/api";
import type { ApiSource } from "@/shared/lib/api-route";
import type { PlanShare } from "@/shared/types/execution-budget";
import { planShareModel } from "../lib/budget-pace";

const CLI_NAMES: Record<PlanShare["cli"], string> = { codex: "Codex", claude: "Claude" };

/**
 * Whether a run runs on this Mac. The Mac app also shows hosted runs, and
 * those keep their money limit, also with no limit set. The run page passes
 * its `source`, since it does not tag its job with one. A capped budget also
 * marks a hosted run: a This Mac budget is always uncapped.
 *
 * @param job The run.
 * @param source Where the run lives; the run page always knows it.
 */
export function isLocalRun(
  job: Pick<OptimizationSummaryResponse, "source" | "execution_budget" | "terminal_evidence">,
  source?: ApiSource,
): boolean {
  if ((source ?? job.source) === "hosted" || !isLocalMode()) return false;
  const budget = job.execution_budget ?? job.terminal_evidence?.execution_budget;
  return budget == null || budget.uncapped;
}

function percent(value: number): string {
  return value.toLocaleString(getActiveIntlLocale(), { maximumFractionDigits: 1 });
}

/** One bar for each share of a CLI plan's weekly limit that a This Mac run may use. */
export function PlanShareBars({ shares }: { shares: PlanShare[] }) {
  return (
    <ul className="flex flex-col gap-3">
      {shares.map((share) => {
        const cli = CLI_NAMES[share.cli] ?? share.cli;
        const model = planShareModel(share);
        return (
          <li key={`${share.cli}:${share.limit}`} className="space-y-1.5 py-1">
            <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
              <span className="text-sm font-medium">
                {model
                  ? formatMsg("usage_tab.plan_share.model_weekly", { cli, model })
                  : formatMsg("usage_tab.plan_share.weekly", { cli })}
              </span>
              {share.stopped && (
                <span className="text-xs font-medium text-destructive">
                  {msg("usage_tab.plan_share.stopped_badge")}
                </span>
              )}
            </div>
            <p className="text-xs text-muted-foreground tabular-nums">
              {formatMsg("usage_tab.plan_share.used", {
                used: percent(share.used_percent),
                limit: percent(share.percent),
              })}
            </p>
            <ProgressBar
              value={share.used_percent}
              max={share.percent}
              tone={share.stopped ? "danger" : "primary"}
            />
            {share.stopped && (
              <p className="text-xs text-muted-foreground">{msg("usage_tab.plan_share.stopped")}</p>
            )}
          </li>
        );
      })}
    </ul>
  );
}
