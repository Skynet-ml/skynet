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
import { cn } from "@/shared/lib/utils";
import { Spinner } from "@/shared/ui/spinner";

import { parseUiSource, type UiElement } from "./ui-block";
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
  const title = str(props.title);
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
    // With no series prop, each numeric column of the first row is a series.
    names = Object.keys(rows[0]!).filter(
      (key) => key !== x && typeof numberCell(rows[0]![key]) === "number",
    );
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
    xLabel: str(props.xLabel),
    yLabel: str(props.yLabel),
    numericX,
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

// The series and slice colours, light then dark. Fixed classes, so no model text reaches CSS.
// Each of the MAX_SLICES slices has its own colour, so two slices that touch never match.
const PALETTE_CLASS = cn(
  "[--ui-chart-1:rgb(51_156_255)] dark:[--ui-chart-1:rgb(131_195_255)]",
  "[--ui-chart-2:rgb(243_136_59)] dark:[--ui-chart-2:rgb(245_154_86)]",
  "[--ui-chart-3:rgb(93_201_119)] dark:[--ui-chart-3:rgb(116_213_139)]",
  "[--ui-chart-4:rgb(235_119_177)] dark:[--ui-chart-4:rgb(240_143_192)]",
  "[--ui-chart-5:rgb(155_121_236)] dark:[--ui-chart-5:rgb(170_145_239)]",
  "[--ui-chart-6:rgb(58_185_177)] dark:[--ui-chart-6:rgb(90_203_194)]",
  "[--ui-chart-7:rgb(222_172_36)] dark:[--ui-chart-7:rgb(238_194_80)]",
  "[--ui-chart-8:rgb(222_77_77)] dark:[--ui-chart-8:rgb(240_120_120)]",
  "[--ui-chart-9:rgb(92_107_192)] dark:[--ui-chart-9:rgb(140_152_230)]",
  "[--ui-chart-10:rgb(140_165_45)] dark:[--ui-chart-10:rgb(178_200_90)]",
  "[--ui-chart-11:rgb(165_115_80)] dark:[--ui-chart-11:rgb(196_150_115)]",
  "[--ui-chart-12:rgb(118_133_150)] dark:[--ui-chart-12:rgb(160_175_190)]",
);

/** The colour of series or slice `i`, below MAX_SLICES. */
export const chartColor = (i: number) => `var(--ui-chart-${i + 1})`;
const color = chartColor;

const HEIGHT = 240;
const TICK = { fontSize: 11, fill: "var(--muted-foreground)" };
const AXIS_LABEL = { fontSize: 11, fill: "var(--muted-foreground)" };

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
const CHART_START = /<(?:pie-)?chart(?![\w-])/gi;

/**
 * Tell whether a chart tag is still streaming at the end of the block.
 *
 * The parser holds back a tag until its last character, so a chart whose data still streams
 * has no node yet. The parser's own tag scan reads each chart tag start from the end: a tag
 * that runs to the end of the text is still streaming. So quotes and braces hide a "/>", and
 * a "<chart" that cannot start a tag, as in `see <chart</text>`, is text.
 *
 * Args:
 *   source: The block's text so far.
 *
 * Returns:
 *   True when the text may end inside a chart tag.
 */
export function chartPending(source: string): boolean {
  const starts = [...source.matchAll(CHART_START)].map((m) => m.index);
  for (const at of starts.reverse()) {
    // Parse a window that doubles until it holds the whole first tag. A parse of the whole
    // tail at each start is quadratic: a long run of "<chart</" took seconds per render.
    for (let size = 64; ; size *= 2) {
      const end = at + size;
      const { nodes, diagnostics } = parseUiSource(source.slice(at, end));
      if (diagnostics.some((d) => d.code === "unterminated_tag" && d.at === 0)) {
        if (end >= source.length) return true;
        continue;
      }
      // A complete chart tag ends the search: an earlier tag cannot run past it.
      if (nodes[0]?.kind === "element") return false;
      break;
    }
  }
  return false;
}

/** The legend: a click on a name hides or shows that series or slice. */
function Legend({
  names,
  hidden,
  toggle,
}: {
  names: string[];
  hidden: ReadonlySet<number>;
  toggle: (i: number) => void;
}) {
  return (
    <div className="flex flex-wrap justify-center gap-x-3 gap-y-1">
      {names.map((name, i) => (
        <button
          key={i}
          type="button"
          aria-pressed={!hidden.has(i)}
          onClick={() => toggle(i)}
          className={cn(
            "flex items-center gap-1.5 rounded px-1 text-xs text-muted-foreground hover:text-foreground",
            hidden.has(i) && "opacity-50 line-through",
          )}
        >
          <span className="size-2.5 shrink-0 rounded-full" style={{ backgroundColor: color(i) }} />
          <span dir="auto">{name}</span>
        </button>
      ))}
    </div>
  );
}

/** The bars, lines, areas or dots of one series. */
function seriesMark(type: ChartType, i: number, name: string, hide: boolean) {
  const common = { key: i, dataKey: `s${i}`, name, hide, isAnimationActive: false };
  switch (type) {
    case "bar":
      return <Bar {...common} fill={color(i)} radius={[3, 3, 0, 0]} maxBarSize={48} />;
    case "line":
      return (
        <Line {...common} stroke={color(i)} strokeWidth={2} dot={{ r: 2.5 }} type="monotone" />
      );
    case "area":
      return (
        <Area
          {...common}
          stroke={color(i)}
          fill={color(i)}
          fillOpacity={0.15}
          strokeWidth={2}
          type="monotone"
        />
      );
    case "scatter":
      return <Scatter {...common} fill={color(i)} />;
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
  const [hidden, setHidden] = React.useState<ReadonlySet<number>>(new Set());
  const toggle = (i: number) =>
    setHidden((old) => {
      const next = new Set(old);
      if (!next.delete(i)) next.add(i);
      return next;
    });
  // The note counts points: a row draws one point in each series. A pie counts slices.
  const [shown, total] =
    model.kind === "pie"
      ? [model.slices.length, model.total]
      : [model.rows.length * model.names.length, model.total * model.names.length];
  return (
    <figure className={cn("m-0 flex min-w-0 flex-col gap-2", PALETTE_CLASS)}>
      {model.title && (
        <figcaption dir="auto" className="text-sm font-medium">
          {model.title}
        </figcaption>
      )}
      {/* Axes run left to right in every language, as numbers and time do. */}
      {/* Only the plot is an image: the legend buttons outside it stay in the a11y tree. */}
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
            // role="img", whose children the a11y tree hides; the legend buttons do the work.
            <PieChart accessibilityLayer={false}>
              <Tooltip content={<UiTooltip />} />
              <Pie
                data={model.slices
                  .map((slice, i) => ({ ...slice, i }))
                  .filter(({ i }) => !hidden.has(i))}
                dataKey="value"
                nameKey="name"
                innerRadius="45%"
                outerRadius="80%"
                paddingAngle={1}
                isAnimationActive={false}
              >
                {model.slices
                  .map((_, i) => i)
                  .filter((i) => !hidden.has(i))
                  .map((i) => (
                    <Cell key={i} fill={color(i)} stroke="var(--background)" />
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
                tick={TICK}
                tickLine={false}
                axisLine={{ stroke: "var(--border)" }}
                label={
                  model.xLabel
                    ? { value: model.xLabel, position: "insideBottom", offset: -4, ...AXIS_LABEL }
                    : undefined
                }
              />
              <YAxis
                tick={TICK}
                tickLine={false}
                axisLine={false}
                width={48}
                label={
                  model.yLabel
                    ? { value: model.yLabel, angle: -90, position: "insideLeft", ...AXIS_LABEL }
                    : undefined
                }
              />
              <Tooltip
                content={<UiTooltip />}
                cursor={{ fill: "var(--muted)", fillOpacity: 0.4, stroke: "var(--border)" }}
              />
              {model.names.map((name, i) => seriesMark(model.type, i, name, hidden.has(i)))}
            </ComposedChart>
          )}
        </ResponsiveContainer>
      </div>
      <Legend
        names={model.kind === "pie" ? model.slices.map((slice) => slice.name) : model.names}
        hidden={hidden}
        toggle={toggle}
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
 *   open: The block's fence is still open, so an unclosed chart may still grow.
 */
export function UiChart({ node, open }: { node: UiElement; open: boolean }) {
  const model = React.useMemo(() => chartModel(node), [node]);
  if (!node.closed && open) return <ChartPlaceholder />;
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
