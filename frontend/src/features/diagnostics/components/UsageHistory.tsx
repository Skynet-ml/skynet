"use client";

import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { ChartTooltip } from "@/shared/charts/chart-utils";
import { formatBytes } from "@/shared/lib/formatters";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { screenText } from "@/shared/lib/screen-texts";
import type { UsageSample } from "../types";

const TICK = { fontSize: "0.625rem", fill: "var(--muted-foreground)" };
const LINE = { stroke: "var(--border)" };

/** One measure over time. Processor and memory have different units, so each gets its own chart. */
function Chart({
  title,
  samples,
  measure,
  format,
  color,
}: {
  title: string;
  samples: UsageSample[];
  measure: "cpu" | "memoryBytes";
  format: (value: number) => string;
  color: string;
}) {
  const text = screenText("diagnostics");
  const values = samples.map((sample) => sample[measure]);
  const average = values.reduce((sum, value) => sum + value, 0) / values.length;
  const time = new Intl.DateTimeFormat(getActiveIntlLocale(), {
    hour: "2-digit",
    minute: "2-digit",
  });
  const rows = samples.map((sample) => ({ ...sample, time: time.format(new Date(sample.at)) }));
  return (
    <figure className="min-w-0">
      <figcaption className="mb-2 flex flex-wrap items-baseline justify-between gap-x-3 text-xs text-muted-foreground tabular-nums">
        <span className="text-sm font-medium text-foreground">{title}</span>
        {text("average_and_peak", { average: format(average), peak: format(Math.max(...values)) })}
      </figcaption>
      {/* Time runs from left to right in each language, as in the other charts. */}
      <div dir="ltr" className="h-36" aria-hidden="true">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={rows} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
            <CartesianGrid vertical={false} className="stroke-muted" />
            <XAxis dataKey="time" minTickGap={48} tick={TICK} axisLine={LINE} tickLine={LINE} />
            <YAxis
              width={60}
              tickCount={4}
              domain={[0, "auto"]}
              tickFormatter={format}
              tick={TICK}
              axisLine={false}
              tickLine={false}
            />
            <Tooltip content={<ChartTooltip formatValue={format} />} />
            <Line
              type="monotone"
              dataKey={measure}
              name={title}
              stroke={color}
              strokeWidth={2}
              dot={false}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </figure>
  );
}

export function UsageHistory({ samples }: { samples: UsageSample[] }) {
  const text = screenText("diagnostics");
  if (samples.length < 2)
    return <p className="text-sm text-muted-foreground">{text("no_history")}</p>;
  return (
    <div className="grid gap-6 sm:grid-cols-2">
      <Chart
        title={text("cpu")}
        samples={samples}
        measure="cpu"
        format={(value) => `${Math.round(value)}%`}
        color="var(--color-chart-1)"
      />
      <Chart
        title={text("memory")}
        samples={samples}
        measure="memoryBytes"
        // A normal space lets the axis break "477 MB" into two lines.
        format={(value) => formatBytes(value).replace(" ", "\u00a0")}
        color="var(--color-chart-2)"
      />
    </div>
  );
}
