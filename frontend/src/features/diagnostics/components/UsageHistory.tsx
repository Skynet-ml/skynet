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
import { msg } from "@/shared/lib/messages";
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
  measure: "cpu" | "memoryBytes" | "readBytes" | "writtenBytes";
  format: (value: number) => string;
  color: string;
}) {
  const values = samples.map((sample) => sample[measure] ?? 0);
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
        {msg("diagnostics.average_and_peak", { average: format(average), peak: format(Math.max(...values)) })}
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

// A normal space lets the axis break "477 MB" into two lines.
const bytes = (value: number) => formatBytes(value).replace(" ", "\u00a0");

export function UsageHistory({ samples }: { samples: UsageSample[] }) {
  if (samples.length < 2)
    return <p className="text-sm text-muted-foreground">{msg("diagnostics.no_history")}</p>;
  return (
    <div className="grid gap-6 sm:grid-cols-2">
      <Chart
        title={msg("diagnostics.cpu")}
        samples={samples}
        measure="cpu"
        format={(value) => `${Math.round(value)}%`}
        color="var(--color-chart-1)"
      />
      <Chart
        title={msg("diagnostics.memory")}
        samples={samples}
        measure="memoryBytes"
        format={bytes}
        color="var(--color-chart-2)"
      />
      {samples[0]!.readBytes !== undefined && (
        <>
          <Chart
            title={msg("diagnostics.disk_reads")}
            samples={samples}
            measure="readBytes"
            format={bytes}
            color="var(--color-chart-3)"
          />
          <Chart
            title={msg("diagnostics.disk_writes")}
            samples={samples}
            measure="writtenBytes"
            format={bytes}
            color="var(--color-chart-4)"
          />
        </>
      )}
    </div>
  );
}
