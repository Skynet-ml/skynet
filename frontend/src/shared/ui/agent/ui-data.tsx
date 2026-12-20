"use client";

/**
 * The data elements of a chat answer's ```ui block: `<chart>` and `<pie-chart>`.
 *
 * A chart reads only literal props. Its colours, sizes and fonts are fixed here, so no
 * model text reaches CSS. A chart that does not validate shows its markup as code.
 */

import * as React from "react";
import {
  Area,
  Bar,
  CartesianGrid,
  Cell,
  ComposedChart,
  Line,
  Pie,
  PieChart,
  ResponsiveContainer,
  Scatter,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { ChartTooltip } from "@/shared/charts/chart-utils";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Spinner } from "@/shared/ui/spinner";

import { clean, MAX_SOURCE, parseUiSource, type UiDiagnostic, type UiElement } from "./ui-block";
import { str, withDefaults, type UiValue } from "./ui-registry";

export const CHART_TYPES = ["bar", "line", "area", "scatter"] as const;
export type ChartType = (typeof CHART_TYPES)[number];

export const MAX_SERIES = 6;
// One chart draws at most this many points; past it, the first rows draw with a note.
export const MAX_POINTS = 500;
// A pie draws at most this many slices, so each slice keeps a colour of its own; past it,
// the largest slices draw with a note.
export const MAX_SLICES = 12;

/** A cartesian chart, ready to draw: rows use the internal keys `x` and `s0`..`s5`. */
export interface CartesianModel {
  kind: "cartesian";
  type: ChartType;
  title?: string;
  xLabel?: string;
  yLabel?: string;
  /** The x values are all numbers, so the x axis is a number line. */
  numericX: boolean;
  /** Every x value is a whole number, so the x axis draws no fractional ticks. */
  integerX: boolean;
  /** The user's key of the x values, which a scatter tooltip shows. */
  xName: string;
  names: string[];
  rows: Array<Record<string, string | number | null>>;
  total: number;
}

/** A pie chart, ready to draw. */
export interface PieModel {
  kind: "pie";
  title?: string;
  slices: Array<{ name: string; value: number }>;
  total: number;
}

export type ChartModel = CartesianModel | PieModel;

type Row = Record<string, UiValue>;

/** True when `value` is an object of a data row, not an array or null. */
const isRow = (value: UiValue): value is Row =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** The rows of `data`, or null unless it is a non-empty array of objects. */
function rowsOf(data: UiValue | undefined): Row[] | null {
  if (!Array.isArray(data) || data.length === 0 || !data.every(isRow)) return null;
  return data as Row[];
}

/** An own value of `row`; a key such as "constructor" never reads the prototype. */
const field = (row: Row, key: string): UiValue | undefined =>
  Object.hasOwn(row, key) ? row[key] : undefined;

// A plain decimal number. Number() also reads "0x10", "0b1" and "Infinity", which no data means.
const DECIMAL = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i;

/** A cell as a finite number, null for a gap, or undefined when it is not a number. */
function numberCell(value: UiValue | undefined): number | null | undefined {
  if (value === undefined || value === null) return null;
  const parsed =
    typeof value === "number"
      ? value
      : typeof value === "string" && DECIMAL.test(value.trim())
        ? Number(value)
        : NaN;
  return Number.isFinite(parsed) ? parsed : undefined;
}

/** The x key: the `x` prop, else the first key of the first row. */
function xKey(props: Record<string, UiValue>, rows: Row[]): string | undefined {
  return str(props.x) ?? Object.keys(rows[0]!)[0];
}

/**
 * Check a `<chart>` or `<pie-chart>` element and turn it into a model to draw.
 *
 * Args:
 *   node: The parsed chart element.
 *
 * Returns:
 *   The model, or null when the props do not make a valid chart: an unknown type, data
 *   that is not an array of row objects, a missing x value, a value that is not a number,
 *   or more than MAX_SERIES series.
 */
export function chartModel(node: UiElement): ChartModel | null {
  const props = withDefaults(node.tag, node.props);
  const rows = rowsOf(props.data);
  if (!rows) return null;
  const x = xKey(props, rows);
  if (x === undefined) return null;
  // An empty title would leave the chart image with no accessible name.
  const title = str(props.title)?.trim() || undefined;
  if (node.tag === "pie-chart") {
    const y =
      str(props.y) ??
      Object.keys(rows[0]!).find(
        (key) => key !== x && typeof numberCell(rows[0]![key]) === "number",
      );
    if (y === undefined) return null;
    const slices: PieModel["slices"] = [];
    for (const row of rows) {
      const name = str(field(row, x));
      const value = numberCell(field(row, y));
      if (name === undefined || typeof value !== "number" || value < 0) return null;
      slices.push({ name, value });
    }
    // Keep the largest slices, in the order of the data, so a cut never drops the slices
    // that hold the most of the pie.
    const kept = new Set(
      slices
        .map((slice, i) => ({ value: slice.value, i }))
        .sort((a, b) => b.value - a.value || a.i - b.i)
        .slice(0, MAX_SLICES)
        .map(({ i }) => i),
    );
    const shownSlices = slices.filter((_, i) => kept.has(i));
    if (!shownSlices.some((slice) => slice.value > 0)) return null;
    return { kind: "pie", title, slices: shownSlices, total: slices.length };
  }
  const type = str(props.type)?.toLowerCase();
  if (!CHART_TYPES.includes(type as ChartType)) return null;
  let names: string[];
  if (props.series === undefined) {
    // With no series prop, a column is a series when its first cell that is not a gap holds
    // a number: a gap in the first row does not drop it, and text after a number still
    // fails the chart below. One pass over the cells, in the order the keys first come.
    const isSeries = new Map<string, boolean | undefined>();
    for (const row of rows)
      for (const key of Object.keys(row)) {
        if (key === x || isSeries.get(key) !== undefined) continue;
        const cell = numberCell(field(row, key));
        isSeries.set(key, cell === null ? undefined : typeof cell === "number");
      }
    names = [...isSeries].filter(([, series]) => series).map(([key]) => key);
  } else {
    const list = Array.isArray(props.series) ? props.series : [props.series];
    const keys = list.map(str);
    if (keys.some((key) => key === undefined)) return null;
    names = [...new Set(keys as string[])];
  }
  if (names.length === 0 || names.length > MAX_SERIES) return null;
  // A series that names no key of any row is a typo; a chart of gaps would hide it.
  if (!names.every((name) => rows.some((row) => Object.hasOwn(row, name)))) return null;
  const out: CartesianModel["rows"] = [];
  for (const row of rows) {
    const xValue = field(row, x);
    if (typeof xValue !== "string" && typeof xValue !== "number") return null;
    const item: CartesianModel["rows"][number] = { x: xValue };
    for (const [i, name] of names.entries()) {
      const value = numberCell(field(row, name));
      if (value === undefined) return null;
      item[`s${i}`] = value;
    }
    out.push(item);
  }
  const numericX = out.every((row) => typeof numberCell(row.x) === "number");
  if (type === "scatter" && !numericX) return null;
  // Cut before the sort, so the note's "first" rows are the first rows of the data.
  const shown = out.slice(0, Math.floor(MAX_POINTS / names.length));
  if (numericX && type !== "bar") {
    for (const row of shown) row.x = Number(row.x);
    // A line drawn over a number axis joins its points in x order.
    shown.sort((a, b) => (a.x as number) - (b.x as number));
  }
  return {
    kind: "cartesian",
    type: type as ChartType,
    title,
    xLabel: str(props.xLabel)?.trim() || undefined,
    yLabel: str(props.yLabel)?.trim() || undefined,
    numericX,
    integerX: numericX && shown.every((row) => Number.isInteger(Number(row.x))),
    xName: x,
    names,
    rows: shown,
    total: out.length,
  };
}

/** The markup of a chart element as the model wrote it, for the fallback code block. */
export function chartSource(node: UiElement): string {
  const props = Object.entries(node.props).map(([name, value]) =>
    typeof value === "string"
      ? `${name}=${JSON.stringify(value)}`
      : `${name}={${JSON.stringify(value)}}`,
  );
  return `<${[node.tag, ...props].join(" ")}/>`;
}

// The design-system chart tokens, light and dark in globals.css. Fixed names, so no model
// text reaches CSS. Each of the MAX_SLICES slices has its own token, so two slices that touch
// never match. The light --chart-2 to --chart-5 have less than 3:1 contrast on white, or
// nearly so, so they come last: the MAX_SERIES series of a line chart never use them.
const CHART_TOKENS = [1, 8, 7, 6, 9, 11, 2, 4, 10, 12, 3, 5];

/** The colour of series or slice `i`, below MAX_SLICES. */
export const chartColor = (i: number) => `var(--chart-${CHART_TOKENS[i] ?? 1})`;

const HEIGHT = 240;
const AXIS_TEXT = { fontSize: 11, fill: "var(--muted-foreground)" };

/** A small box that holds the place of a chart whose markup is still streaming. */
export function ChartPlaceholder() {
  return (
    <div
      role="status"
      className="flex items-center justify-center gap-2 rounded-lg border border-dashed border-border text-sm text-muted-foreground"
      style={{ height: HEIGHT }}
    >
      <Spinner size="sm" />
      {msg("shared.agent.ui_chart_drawing")}
    </div>
  );
}

// A "<" and a chart tag name, in any case, as the parser reads tag names.
const CHART_START = /<(?:pie-)?chart(?![\w-])/iy;

/**
 * Tell whether a chart tag is still streaming at the end of the block.
 *
 * The parser holds back a tag until its last character, so a chart whose data still streams
 * has no node yet. The streaming parse reports the tag it holds back, so quotes and braces
 * hide a "/>", a "<chart" that cannot start a tag, as in `see <chart</text>`, is text, and a
 * "<chart" in a quote that is still open, as in `{"<chart`, is no tag. One parse keeps the
 * check linear in the text.
 *
 * Args:
 *   source: The block's text so far.
 *   diagnostics: The diagnostics of the streaming parse of `source`, when the caller has it.
 *
 * Returns:
 *   True when the text ends inside a chart tag.
 */
export function chartPending(
  source: string,
  diagnostics: readonly UiDiagnostic[] = parseUiSource(source, true).diagnostics,
): boolean {
  const at = diagnostics.find((d) => d.code === "pending_tag")?.at;
  if (at === undefined) return false;
  // Diagnostic offsets count in the text that the parser reads: cut to its cap and cleaned.
  CHART_START.lastIndex = at;
  return CHART_START.test(clean(source.slice(0, MAX_SOURCE)));
}

/** The legend: the colour and name of each series or slice. A chart holds no controls. */
function Legend({ names }: { names: string[] }) {
  return (
    <ul className="m-0 flex list-none flex-wrap justify-center gap-x-3 gap-y-1 p-0">
      {names.map((name, i) => (
        <li key={i} className="flex items-center gap-1.5 px-1 text-xs text-muted-foreground">
          <span
            className="size-2.5 shrink-0 rounded-full"
            style={{ backgroundColor: chartColor(i) }}
          />
          <span dir="auto">{name}</span>
        </li>
      ))}
    </ul>
  );
}

/** The bars, lines, areas or dots of one series. */
function seriesMark(type: ChartType, i: number, name: string) {
  const common = { dataKey: `s${i}`, name, isAnimationActive: false };
  switch (type) {
    case "bar":
      return <Bar key={i} {...common} fill={chartColor(i)} radius={[3, 3, 0, 0]} maxBarSize={48} />;
    case "line":
      return (
        <Line
          key={i}
          {...common}
          stroke={chartColor(i)}
          strokeWidth={2}
          dot={{ r: 2.5 }}
          type="monotone"
        />
      );
    case "area":
      return (
        <Area
          key={i}
          {...common}
          stroke={chartColor(i)}
          fill={chartColor(i)}
          fillOpacity={0.15}
          strokeWidth={2}
          type="monotone"
        />
      );
    case "scatter":
      return <Scatter key={i} {...common} fill={chartColor(i)} />;
  }
}

/** The shared chart tooltip; an x value of 0 still shows as its title. */
export function UiTooltip({
  label,
  ...rest
}: Omit<React.ComponentProps<typeof ChartTooltip>, "label"> & { label?: string | number }) {
  return (
    <ChartTooltip
      {...rest}
      label={label === undefined || label === null ? undefined : String(label)}
    />
  );
}

/** Draw a valid chart model. */
function ChartView({ model }: { model: ChartModel }) {
  // The note counts points: a row draws one point in each series. A pie counts slices.
  const [shown, total] =
    model.kind === "pie"
      ? [model.slices.length, model.total]
      : [model.rows.length * model.names.length, model.total * model.names.length];
  return (
    // recharts draws a percent-wide plot at 0 px in a box with no width of its own, as in a
    // centred column or a row: so the figure takes the full width, or a share of the row.
    <figure className="m-0 flex w-full min-w-60 flex-1 flex-col gap-2">
      {model.title && (
        <figcaption dir="auto" className="text-sm font-medium">
          {model.title}
        </figcaption>
      )}
      {/* Axes run left to right in every language, as numbers and time do. */}
      {/* Only the plot is an image: the legend names outside it stay in the a11y tree. */}
      <div
        dir="ltr"
        style={{ height: HEIGHT }}
        role="img"
        aria-label={model.title ?? msg("shared.agent.ui_chart_label")}
        className="min-w-0"
      >
        <ResponsiveContainer width="100%" height="100%">
          {model.kind === "pie" ? (
            // recharts' accessibility layer adds a focusable role="application" inside our
            // role="img", whose children the a11y tree hides; the legend names the slices.
            // Pie also makes its own layer a tab stop unless rootTabIndex says otherwise.
            <PieChart accessibilityLayer={false}>
              <Tooltip content={<UiTooltip />} />
              <Pie
                data={model.slices}
                dataKey="value"
                nameKey="name"
                innerRadius="45%"
                outerRadius="80%"
                paddingAngle={1}
                isAnimationActive={false}
                rootTabIndex={-1}
              >
                {model.slices.map((_, i) => (
                  <Cell key={i} fill={chartColor(i)} stroke="var(--background)" />
                ))}
              </Pie>
            </PieChart>
          ) : (
            <ComposedChart
              data={model.rows}
              margin={{ top: 8, right: 12, left: 0, bottom: 8 }}
              accessibilityLayer={false}
            >
              <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" vertical={false} />
              <XAxis
                dataKey="x"
                // A scatter tooltip names the x value by the axis name, else by "x".
                name={model.xLabel ?? model.xName}
                type={model.numericX && model.type !== "bar" ? "number" : "category"}
                domain={["dataMin", "dataMax"]}
                allowDecimals={!model.integerX}
                tick={AXIS_TEXT}
                tickLine={false}
                axisLine={{ stroke: "var(--border)" }}
                label={
                  model.xLabel
                    ? { value: model.xLabel, position: "insideBottom", offset: -4, ...AXIS_TEXT }
                    : undefined
                }
              />
              <YAxis
                tick={AXIS_TEXT}
                tickLine={false}
                axisLine={false}
                // Fits the widest tick value, so a value in the millions is not cut at the edge.
                width="auto"
                label={
                  model.yLabel
                    ? { value: model.yLabel, angle: -90, position: "insideLeft", ...AXIS_TEXT }
                    : undefined
                }
              />
              <Tooltip
                content={<UiTooltip />}
                cursor={{ fill: "var(--muted)", fillOpacity: 0.4, stroke: "var(--border)" }}
              />
              {model.names.map((name, i) => seriesMark(model.type, i, name))}
            </ComposedChart>
          )}
        </ResponsiveContainer>
      </div>
      <Legend
        names={model.kind === "pie" ? model.slices.map((slice) => slice.name) : model.names}
      />
      {total > shown && (
        <p dir="auto" className="m-0 text-xs text-muted-foreground">
          {formatMsg(
            model.kind === "pie"
              ? "shared.agent.ui_chart_truncated_slices"
              : "shared.agent.ui_chart_truncated",
            {
              shown: String(shown),
              total: String(total),
            },
          )}
        </p>
      )}
    </figure>
  );
}

/**
 * Draw a `<chart>` or `<pie-chart>` element.
 *
 * Args:
 *   node: The chart element.
 */
export function UiChart({ node }: { node: UiElement }) {
  const model = React.useMemo(() => chartModel(node), [node]);
  if (!model)
    return (
      <pre
        dir="ltr"
        className="max-w-full overflow-x-auto rounded-lg bg-muted p-2 text-start font-mono text-xs whitespace-pre-wrap"
      >
        {chartSource(node)}
      </pre>
    );
  return <ChartView model={model} />;
}
