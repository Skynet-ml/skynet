"use client";

import { useState } from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { Segmented } from "@/shared/ui/segmented";
import type { SlowSteps } from "../types";

/** A step is mostly shorter than a second, so it keeps its milliseconds until then. */
const time = (milliseconds: number) =>
  new Intl.NumberFormat(getActiveIntlLocale(), {
    style: "unit",
    unit: milliseconds < 1000 ? "millisecond" : "second",
    unitDisplay: "short",
    maximumFractionDigits: milliseconds < 1000 ? 0 : 1,
  }).format(milliseconds < 1000 ? milliseconds : milliseconds / 1000);

/** The steps of the chat service that took longest, or that ran most. */
export function SlowStepsList({ steps }: { steps: SlowSteps | null }) {
  const [view, setView] = useState<"slowest" | "frequent">("slowest");
  if (!steps)
    return <p className="text-sm text-muted-foreground">{msg("diagnostics.slow_unread")}</p>;
  if (steps.slowest.length === 0 && steps.frequent.length === 0)
    return <p className="text-sm text-muted-foreground">{msg("diagnostics.no_steps")}</p>;
  const number = new Intl.NumberFormat(getActiveIntlLocale());
  const rows =
    view === "slowest"
      ? steps.slowest.map((step) => ({
          name: step.name,
          value: time(step.milliseconds),
          detail: formatRelativeTime(step.at),
        }))
      : steps.frequent.map((step) => ({
          name: step.name,
          value: msg("diagnostics.step_times", { count: number.format(step.count) }),
          detail: msg("diagnostics.step_detail", {
            average: time(step.averageMs),
            longest: time(step.longestMs),
            failures: number.format(step.failures),
          }),
        }));
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground tabular-nums">
          {msg("diagnostics.slow_count", {
            count: number.format(steps.count),
            time: time(steps.thresholdMs),
          })}
        </p>
        <Segmented
          size="sm"
          square
          fitLabels
          label={msg("diagnostics.slow")}
          value={view}
          onChange={(value) => setView(value as typeof view)}
          options={[
            { value: "slowest", label: msg("diagnostics.slowest") },
            { value: "frequent", label: msg("diagnostics.most_frequent") },
          ]}
        />
      </div>
      <ul className="divide-y divide-border/40">
        {rows.map((row, index) => (
          <li key={index} className="flex items-baseline justify-between gap-4 py-2 text-sm">
            <div className="min-w-0">
              {row.name ? (
                <bdi dir="ltr" className="font-mono text-xs [overflow-wrap:anywhere]">
                  {row.name}
                </bdi>
              ) : (
                msg("diagnostics.other_step")
              )}
              <p className="text-xs text-muted-foreground tabular-nums">{row.detail}</p>
            </div>
            <span className="shrink-0 tabular-nums">{row.value}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
