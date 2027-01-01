"use client";

import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone } from "@/shared/ui/skeleton";
import { Sparkle, Info, Crown } from "@/shared/ui/icons";
import { Tooltip, TooltipTrigger, TooltipContent } from "@/shared/ui/primitives/tooltip";
import { cn } from "@/shared/lib/utils";
import { Segmented } from "@/shared/ui/segmented";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { useLocale } from "@/shared/providers";
import { dirForLocale } from "@/shared/lib/locale";
import type { SplitPlan } from "@/shared/types/api";

// Plain controls rather than a wizard context, so any wizard (or a card that
// builds its own plan) can drive it.
export interface SplitPlanControls {
  splitPlan: SplitPlan | null;
  splitMode: "auto" | "manual";
  setSplitMode: (mode: "auto" | "manual") => void;
  profileLoading: boolean;
}

const percent = (value: number): string => `${Math.round(value * 100)}%`;

// Tier thresholds mirror backend planner.py (recommend_split / _recommend_fractions):
// the split fractions are chosen there from the total row count plus the engine hint,
// so we recover the matching rationale from the plan's counts and engine and localize
// it through the UI catalog. The backend only ships Hebrew copy for these, so rendering
// them client-side is what gives every locale its own translation (and correct direction).
const TIER_TINY = 30;
const TIER_SMALL = 80;
const TIER_MEDIUM = 300;

function rationaleKey({ counts, engine }: SplitPlan): MessageKey {
  const total = counts.train + counts.val + counts.test;
  if (engine === "best_of_n") {
    if (total < TIER_TINY) return "submit.split.rationale.best_of_n.pooled";
    if (counts.train > 0) return "submit.split.rationale.best_of_n.capped";
    return "submit.split.rationale.best_of_n.holdout";
  }
  if (total < TIER_TINY) return "submit.split.rationale.tiny";
  if (total < TIER_SMALL) return "submit.split.rationale.small";
  if (total < TIER_MEDIUM) return "submit.split.rationale.medium";
  return "submit.split.rationale.large";
}

export function SplitRecommendationCard({ w }: { w: SplitPlanControls }) {
  const { splitPlan, splitMode, setSplitMode, profileLoading } = w;
  // The rationale/warning copy is portaled into a Radix tooltip, where the `rtl:`
  // variant doesn't fire — drive direction off the locale explicitly instead.
  const { locale } = useLocale();
  const dir = dirForLocale(locale);

  if (!splitPlan) {
    if (profileLoading) {
      return (
        <SkeletonStatus label={msg("submit.split.recommended_title")}>
          <div className="rounded-xl border border-[#C8B9A8]/50 dark:border-[#6c6256]/50 bg-background overflow-hidden">
            <div className="flex flex-col items-stretch gap-3 px-3.5 pt-3 pb-2.5 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex items-center gap-2">
                <Bone className="size-5 rounded-none" />
                <Bone className="h-3.5 w-32" />
              </div>
              <Bone className="h-8 sm:w-36" />
            </div>
            <div className="space-y-2.5 px-3.5 pb-3">
              <Bone className="h-2.5 rounded-none" />
              <div className="grid grid-cols-3 gap-2">
                <Bone className="h-10" />
                <Bone className="h-10" />
                <Bone className="h-10" />
              </div>
            </div>
          </div>
        </SkeletonStatus>
      );
    }
    return null;
  }

  const { fractions, counts } = splitPlan;
  const total = counts.train + counts.val + counts.test;
  const rationaleText = msg(rationaleKey(splitPlan), {
    total,
    train_count: counts.train,
    val_count: counts.val,
    test_count: counts.test,
  });
  const hasRationale = total > 0;

  return (
    <div className="rounded-xl border border-[#C8B9A8]/50 dark:border-[#6c6256]/50 bg-background overflow-hidden">
      <div className="px-3.5 pt-3 pb-2.5">
        <div className="flex flex-col items-stretch gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-2 text-primary">
            <span className="inline-flex h-5 w-5 items-center justify-center bg-primary-fill text-primary-foreground">
              <Crown className="h-3 w-3" />
            </span>
            <span className="text-[13px] font-semibold tracking-tight">
              {msg("submit.split.recommended_title")}
            </span>
            {hasRationale && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    aria-label={msg("submit.split.rationale_aria")}
                    className="group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 -my-3 inline-flex size-[44px] items-center justify-center rounded-soft text-muted-foreground/60 transition-colors duration-150 ease-out hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring motion-reduce:transition-none lg:my-0 lg:size-6"
                  >
                    <Info className="size-3.5" />
                  </button>
                </TooltipTrigger>
                <TooltipContent
                  side="bottom"
                  sideOffset={8}
                  dir={dir}
                  className="max-w-[min(320px,92vw)] rounded-xl px-4 py-3 text-start"
                >
                  <div className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                    <Sparkle className="h-3 w-3" />
                    {msg("submit.split.rationale_title")}
                  </div>
                  <ul className="space-y-1.5 text-[12px] leading-relaxed">
                    <li className="flex gap-2">
                      <span className="mt-[7px] inline-block h-1 w-1 shrink-0 bg-current" />
                      <span>{rationaleText}</span>
                    </li>
                  </ul>
                </TooltipContent>
              </Tooltip>
            )}
          </div>
          <ModeToggle value={splitMode} onChange={setSplitMode} />
        </div>
      </div>

      <div
        className={cn(
          "grid transition-[grid-template-rows,opacity] duration-200 ease-out",
          splitMode === "auto" ? "grid-rows-[1fr] opacity-100" : "grid-rows-[0fr] opacity-0",
        )}
      >
        <div className="overflow-hidden">
          <div className="px-3.5 pb-3 space-y-2.5">
            <div className="flex h-2.5 overflow-hidden bg-muted">
              <div
                className="bg-primary-fill transition-[width] duration-300 ease-out"
                style={{ width: `${fractions.train * 100}%` }}
              />
              <div
                className="bg-chart-3 transition-[width] duration-300 ease-out"
                style={{ width: `${fractions.val * 100}%` }}
              />
              <div
                className="bg-muted-foreground transition-[width] duration-300 ease-out"
                style={{ width: `${fractions.test * 100}%` }}
              />
            </div>
            <div className="grid grid-cols-3 gap-2">
              <PlanChip
                color="var(--primary)"
                label={msg("submit.split.label_train")}
                percent={percent(fractions.train)}
                count={counts.train}
              />
              <PlanChip
                color="var(--chart-3)"
                label={msg("submit.split.label_val")}
                percent={percent(fractions.val)}
                count={counts.val}
              />
              <PlanChip
                color="var(--muted-foreground)"
                label={msg("submit.split.label_test")}
                percent={percent(fractions.test)}
                count={counts.test}
              />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

function ModeToggle({
  value,
  onChange,
}: {
  value: "auto" | "manual";
  onChange: (mode: "auto" | "manual") => void;
}) {
  return (
    <Segmented<"auto" | "manual">
      size="sm"
      className="w-full sm:w-auto"
      value={value}
      onChange={onChange}
      options={[
        { value: "auto", label: msg("submit.split.mode_auto") },
        { value: "manual", label: msg("submit.split.mode_manual") },
      ]}
    />
  );
}

function PlanChip({
  color,
  label,
  percent,
  count,
}: {
  color: string;
  label: string;
  percent: string;
  count: number;
}) {
  return (
    <div className="rounded-lg bg-white/70 dark:bg-white/5 px-2.5 py-1.5">
      <div className="flex items-center gap-1.5">
        <span
          className="inline-block w-1.5 h-1.5"
          style={{ backgroundColor: color }}
        />
        <span className="text-[10.5px] font-medium uppercase tracking-wide text-muted-foreground">
          {label}
        </span>
      </div>
      <div className="mt-1 flex items-baseline gap-1.5 text-primary">
        <span
          className="font-semibold tabular-nums tracking-tight text-[17px] leading-none"
          dir="ltr"
        >
          {percent}
        </span>
        <span className="text-[10.5px] tabular-nums text-muted-foreground" dir="ltr">
          {count.toLocaleString(getActiveIntlLocale())}
        </span>
      </div>
    </div>
  );
}
