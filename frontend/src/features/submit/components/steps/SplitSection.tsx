"use client";

import { EmptyState } from "@/shared/ui/empty-state";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/shared/ui/primitives/card";
import { Label } from "@/shared/ui/primitives/label";
import { Badge } from "@/shared/ui/primitives/badge";
import { NumberInput } from "@/shared/ui/number-input";
import { HelpTip } from "@/shared/ui/help-tip";
import { tip } from "@/shared/lib/tooltips";
import { TERMS } from "@/shared/lib/terms";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";

import type { SplitFractions } from "@/shared/types/api";
import { SplitRecommendationCard, type SplitPlanControls } from "../SplitRecommendationCard";
import { GuidedChoiceLine, isVisible, useExperienceLevel } from "@/features/experience";
import { useSettingsActions } from "@/features/settings";

export interface SplitControls extends SplitPlanControls {
  split: SplitFractions;
  updateSplit: (field: keyof SplitFractions, value: string) => void;
  splitSum: number;
}

// The recommendation card carries the mode switch; the manual fractions
// only appear once the user picks manual selection, each with the number
// of examples it takes from the dataset.
export function SplitSection({ w, totalRows }: { w: SplitControls; totalRows: number }) {
  const { openTo } = useSettingsActions();
  const { split, updateSplit, splitSum, splitMode, splitPlan, profileLoading } = w;
  const locale = getActiveIntlLocale();
  // Guided keeps the recommended split and says so; a manual split the user
  // (or a draft) set stays fully on screen.
  const level = useExperienceLevel();
  const guidedAuto = !isVisible("wizard.split", level) && splitMode === "auto";
  // The plan's counts follow the run's own rules (small datasets, train never
  // empty, a split scaled to sum to 1), so each field shows what the run uses.
  const counts = splitPlan?.counts ?? { train: 0, val: 0, test: 0 };
  const examples = (count: number) =>
    msg("submit.split.example_count", {
      count: new Intl.NumberFormat(locale).format(count),
    });

  return (
    <Card
      className="border-border/50 bg-card/80 backdrop-blur-xl"
      data-tutorial="wizard-step-6"
    >
      <CardHeader className="px-4 sm:px-6">
        <div className="flex items-center justify-between">
          <CardTitle className="text-lg">
            <HelpTip text={tip("data.split_explanation")}>
              {msg("auto.features.submit.components.steps.paramsstep.4")}
              {TERMS.dataset}
            </HelpTip>
          </CardTitle>
          {splitSum !== 1 && (
            <Badge variant="destructive" size="sm">
              {msg("auto.features.submit.components.steps.paramsstep.5")}
              {splitSum}
            </Badge>
          )}
        </div>
        <CardDescription>{msg("submit.split.step_desc")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 px-4 sm:px-6" data-tutorial="data-splits">
        {guidedAuto ? (
          <GuidedChoiceLine
            text={msg("experience.guided.split")}
            onShowMore={() => openTo("account")}
          />
        ) : (
          <>
            {!splitPlan && !profileLoading && (
              <EmptyState variant="list" title={msg("submit.split.empty")} />
            )}
            <SplitRecommendationCard w={w} />
            {splitMode === "manual" && (
              <div className="space-y-3">
                <div className="flex h-3 rounded-full overflow-hidden">
                  <div
                    className="bg-primary-fill transition-all"
                    style={{ width: `${split.train * 100}%` }}
                  />
                  <div
                    className="bg-chart-3 transition-all"
                    style={{ width: `${split.val * 100}%` }}
                  />
                  <div
                    className="bg-muted-foreground transition-all"
                    style={{ width: `${split.test * 100}%` }}
                  />
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                  <div className="space-y-1">
                    <Label htmlFor="split-train" className="flex items-center gap-1.5 text-xs">
                      <span className="inline-block w-2 h-2 rounded-full bg-primary-fill" />
                      <HelpTip text={tip("data.split.train")}>
                        {msg("submit.split.label_train")}
                      </HelpTip>
                    </Label>
                    <NumberInput
                      id="split-train"
                      step={0.05}
                      min={0}
                      max={1}
                      value={split.train}
                      onChange={(v) => updateSplit("train", String(v))}
                    />
                    {totalRows > 0 && (
                      <p
                        className="text-xs tabular-nums text-muted-foreground"
                        aria-live="polite"
                        dir="auto"
                      >
                        {examples(counts.train)}
                      </p>
                    )}
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="split-val" className="flex items-center gap-1.5 text-xs">
                      <span className="inline-block w-2 h-2 rounded-full bg-chart-3" />
                      <HelpTip text={tip("data.split.val")}>
                        {msg("submit.split.label_val")}
                      </HelpTip>
                    </Label>
                    <NumberInput
                      id="split-val"
                      step={0.05}
                      min={0}
                      max={1}
                      value={split.val}
                      onChange={(v) => updateSplit("val", String(v))}
                    />
                    {totalRows > 0 && (
                      <p
                        className="text-xs tabular-nums text-muted-foreground"
                        aria-live="polite"
                        dir="auto"
                      >
                        {examples(counts.val)}
                      </p>
                    )}
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="split-test" className="flex items-center gap-1.5 text-xs">
                      <span className="inline-block w-2 h-2 rounded-full bg-muted-foreground" />
                      <HelpTip text={tip("data.split.test")}>
                        {msg("submit.split.label_test")}
                      </HelpTip>
                    </Label>
                    <NumberInput
                      id="split-test"
                      step={0.05}
                      min={0}
                      max={1}
                      value={split.test}
                      onChange={(v) => updateSplit("test", String(v))}
                    />
                    {totalRows > 0 && (
                      <p
                        className="text-xs tabular-nums text-muted-foreground"
                        aria-live="polite"
                        dir="auto"
                      >
                        {examples(counts.test)}
                      </p>
                    )}
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
