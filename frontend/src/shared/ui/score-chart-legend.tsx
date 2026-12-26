import { msg } from "@/shared/lib/messages";

/** Names the two lines of ScoreChart, which touch screens cannot hover. It is a file of its own so the chart library stays in its own chunk. */
export function ScoreChartLegend() {
  const lines = [
    { label: msg("shared.score_chart.version_score"), color: "var(--color-chart-4)" },
    { label: msg("shared.score_chart.best"), color: "var(--color-chart-2)" },
  ];
  return (
    <ul className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
      {lines.map(({ label, color }) => (
        <li key={label} className="flex items-center gap-1.5">
          <span
            aria-hidden="true"
            className="h-0.5 w-4 rounded-full"
            style={{ background: color }}
          />
          {label}
        </li>
      ))}
    </ul>
  );
}
