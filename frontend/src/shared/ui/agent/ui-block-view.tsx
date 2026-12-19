"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/primitives/badge";
import { ProgressBar } from "@/shared/ui/progress-bar";
import { Spinner } from "@/shared/ui/spinner";

import { parseUiBlock, rawText, uiText, type UiElement, type UiNode } from "./ui-block";
import {
  OpenContext,
  isCopyButton,
  UiButton,
  UiCheckbox,
  options,
  UiChoice,
  UiFormScope,
  UiSlider,
  UiTextField,
} from "./ui-controls";
import { chartPending, ChartPlaceholder, UiChart } from "./ui-data";
import { flag, num, str, withDefaults } from "./ui-registry";
import {
  boxStyle,
  clampStyle,
  COLOR,
  dividerStyle,
  headingLevel,
  length,
  LIST_MARKER,
  LOADING_SIZE,
  space,
  textClass,
  truncateClass,
  weightClass,
} from "./ui-style";

export { UiActionsContext, type UiActions } from "./ui-controls";

/** What the chat around a block lends it: markdown and math drawing, and its link rule. */
export interface UiBlockHost {
  /** Draw markdown text, as the chat draws its answers. */
  renderMarkdown?: (text: string) => React.ReactNode;
  /** Draw one TeX formula as a block. */
  renderMath?: (tex: string) => React.ReactNode;
  /** When set, a link whose href fails this check shows as plain text. */
  allowLink?: (href: string) => boolean;
}

const NO_HOST: UiBlockHost = {};

const HostContext = React.createContext<UiBlockHost>(NO_HOST);

/**
 * Draw `nodes`. A node's React key is its `key` prop, else its index, so a node keeps its
 * state while siblings stream in before it. Only the first node with a given key uses it,
 * so a repeated key that streams in later does not remount the first.
 *
 * With `only`, the parent is a table, row or list: it draws just those child tags.
 */
function Nodes({ nodes, only }: { nodes: readonly UiNode[]; only?: readonly string[] }) {
  const seen = new Set<string>();
  return nodes.map((node, i) => {
    if (only && (node.kind === "text" || !only.includes(node.tag))) return null;
    const keyed = node.kind === "element" && node.key !== undefined && !seen.has(node.key);
    if (keyed) seen.add(node.key!);
    return (
      <UiNodeView
        key={keyed ? `k:${node.key}` : `i:${i}`}
        node={node}
        inPlace={only !== undefined}
      />
    );
  });
}

// Screen readers get the shown share in percent and the written value, so a 0.82 of 1 score is
// not rounded to 1. With no label, the written value names the bar.
function UiProgress({ label, value, max }: { label?: string; value?: string; max: number }) {
  const labelId = React.useId();
  const valueId = React.useId();
  const pct = max > 0 ? Math.round(Math.max(0, Math.min(1, num(value, 0) / max)) * 100) : 0;
  return (
    <div className="flex min-w-40 flex-1 flex-col gap-1">
      <div className="flex justify-between gap-2 text-xs text-muted-foreground">
        <span id={labelId} dir="auto">
          {label}
        </span>
        <span id={valueId} className="tabular-nums">
          {value}
        </span>
      </div>
      <ProgressBar
        value={pct}
        aria-valuenow={pct}
        aria-valuetext={value}
        aria-labelledby={label ? labelId : valueId}
      />
    </div>
  );
}

// A link inside a link would nest <a> elements, which HTML does not allow.
const InLinkContext = React.createContext(false);
// True inside a box that holds a control: no box there may size, scroll or squeeze it.
const ControlZoneContext = React.createContext(false);

// True inside a quote, list or stat that holds a control. Their indents add up level by level
// and could push a field out of view, so only the outermost one keeps its indent.
const ZoneIndentContext = React.createContext(false);
// True inside a table that holds a control and so draws its rows as wrapping lines.
const StackedTableContext = React.createContext(false);
// A th in a row of only th cells heads its column; any other th heads its row.
const HeaderRowContext = React.createContext(true);

/** A link that opens in a new tab: http and https only, and only if the chat allows the href. */
function UiLink({ node }: { node: UiElement }) {
  const { allowLink } = React.useContext(HostContext);
  const inLink = React.useContext(InLinkContext);
  const href = str(node.props.href);
  let safe = false;
  try {
    safe = href !== undefined && ["http:", "https:"].includes(new URL(href).protocol);
  } catch {
    // An href that is not an absolute URL shows as text.
  }
  const content = <Nodes nodes={node.children} />;
  // A link may hold only inline text: a click on a control inside it would also open the link.
  if (inLink || !inlineOnly(node) || !safe || (allowLink && !allowLink(href!)))
    return <span>{content}</span>;
  return (
    <InLinkContext.Provider value>
      <a
        href={href}
        title={str(node.props.title)}
        target="_blank"
        rel="noreferrer noopener"
        className="text-primary underline underline-offset-2"
      >
        {node.children.length > 0 ? content : href}
      </a>
    </InLinkContext.Provider>
  );
}

const colorClass = (name: string | undefined) =>
  name !== undefined && Object.hasOwn(COLOR, name) ? COLOR[name] : undefined;

const INLINE = new Set(["bold", "italic", "underline", "strikethrough", "code", "escape", "link"]);

// A clamp hides lines past the limit, and a form must never send a field the user cannot see.
// So only text with nothing but inline marks may clamp.
function inlineOnly(node: UiElement): boolean {
  return node.children.every(
    (child) => child.kind === "text" || (INLINE.has(child.tag) && inlineOnly(child)),
  );
}

const CONTAINERS = new Set(["box", "col", "row", "stack", "card", "grid", "grid-item", "form"]);

const CONTROLS = new Set([
  "button",
  "input",
  "textarea",
  "date-picker",
  "checkbox",
  "radio-group",
  "select",
  "segmented-control",
  "slider",
]);

/** True when `node` holds a control at any depth. */
function holdsControl(node: UiElement): boolean {
  return node.children.some(
    (child) => child.kind === "element" && (CONTROLS.has(child.tag) || holdsControl(child)),
  );
}

// A size, a scroll, a tight column or a run of empty space could move a control out of view
// or under the next sibling, and its form would still send it. So inside a box that holds a
// control, no box takes a size, rows wrap, a grid draws its cells as wrapping items, spacing
// stays small, and an element that shows nothing draws nothing.
const SIZE_PROPS = [
  "width",
  "height",
  "minWidth",
  "maxWidth",
  "minHeight",
  "maxHeight",
  "flex",
  "aspectRatio",
  "scrollable",
  "clip",
];

// The largest gap or padding step inside a box that holds a control.
const MAX_ZONE_SPACE = 4;

// Elements that show their content through props, not through their children.
const PROP_CONTENT = new Set(["stat", "progress", "loading", "divider", "chart", "pie-chart"]);

/** True when `node` or an element inside it shows content: a control, a prop or a character. */
function showsSomething(node: UiElement): boolean {
  return (
    CONTROLS.has(node.tag) ||
    PROP_CONTENT.has(node.tag) ||
    (node.tag === "link" && str(node.props.href) !== undefined) ||
    node.children.some((child) =>
      child.kind === "text" ? child.text.trim() !== "" : showsSomething(child),
    )
  );
}

// A cell or list item keeps its place even when empty: a dropped one would shift the columns
// or the numbers after it.
const KEEPS_PLACE = new Set(["th", "td", "list-item"]);

const RTL_LETTER = /[\p{sc=Hebrew}\p{sc=Arabic}\p{sc=Syriac}\p{sc=Thaana}\p{sc=Nko}]/u;

/** The first letter of the block's text and labels, in reading order; code and math skipped. */
function firstLetter(nodes: UiNode[]): string | undefined {
  for (const node of nodes) {
    if (node.kind === "text") {
      const letter = /\p{L}/u.exec(node.text)?.[0];
      if (letter) return letter;
      continue;
    }
    if (node.tag === "code" || node.tag === "math") continue;
    const letter = /\p{L}/u.exec(str(node.props.label) ?? "")?.[0] ?? firstLetter(node.children);
    if (letter) return letter;
  }
  return undefined;
}

/**
 * The block's direction, from its first letter.
 *
 * Not dir="auto": nearly every text inside sets its own dir, and dir="auto" skips those, so a
 * Hebrew block would find no letter and lay out its rows and controls left to right.
 */
function blockDir(nodes: UiNode[]): "rtl" | "ltr" | undefined {
  const letter = firstLetter(nodes);
  if (!letter) return undefined;
  return RTL_LETTER.test(letter) ? "rtl" : "ltr";
}

/** Draw a layout element: a flex box, a card, a grid or a form. */
function UiContainer({ node }: { node: UiElement }) {
  const inZone = React.useContext(ControlZoneContext);
  const zone = inZone || holdsControl(node);
  const props = withDefaults(node.tag, node.props);
  if (zone) {
    for (const name of SIZE_PROPS) delete props[name];
    // Padding adds up through nested boxes, so only the outermost box of the zone keeps it.
    for (const name of ["gap", "rowGap", "columnGap", "padding"]) {
      if (props[name] === undefined) continue;
      if (name === "padding" && inZone) delete props[name];
      else props[name] = Math.min(num(props[name], 0), MAX_ZONE_SPACE);
    }
  }
  let shadow = false;
  if (node.tag === "card") {
    const variant = str(props.variant);
    shadow = flag(props.shadow);
    // A card reads no border prop: its variant sets the frame.
    props.border = variant === "outline";
    if (variant === "soft" && node.props.background === undefined)
      props.background = "surface-secondary";
    if (variant === "ghost" || variant === "plain" || variant === "none") {
      if (node.props.background === undefined) delete props.background;
      if (node.props.padding === undefined) delete props.padding;
    }
    // In a control zone the card takes no size, so size full gives it no width.
    if (!zone && props.size === "full" && props.width === undefined) props.width = "full";
  }
  const { className, style } = boxStyle(zone ? { ...props, wrap: true } : props);
  // A col or row has its direction in its name; any other box reads the prop.
  const row =
    node.tag === "row" || (node.tag !== "col" && node.tag !== "grid" && props.direction === "row");
  const grid = node.tag === "grid" && !zone;
  if (grid) {
    const columns = Math.max(1, Math.min(12, Math.floor(num(props.columns, 2))));
    const minChild = length(props.minChildWidth);
    style.gridTemplateColumns =
      minChild && minChild !== "auto" && minChild !== "fit-content"
        ? `repeat(auto-fill, minmax(min(${minChild}, 100%), 1fr))`
        : `repeat(${columns}, minmax(0, 1fr))`;
    const rows = Math.floor(num(props.rows, 0));
    if (rows >= 1 && rows <= 12) style.gridTemplateRows = `repeat(${rows}, auto)`;
  }
  if (node.tag === "grid-item" && !zone) {
    const span = Math.max(1, Math.min(12, Math.floor(num(props.span, 1))));
    style.gridColumn = `span ${span} / span ${span}`;
    const rowSpan = Math.floor(num(props.rowSpan, 1));
    if (rowSpan > 1)
      style.gridRow = `span ${Math.min(12, rowSpan)} / span ${Math.min(12, rowSpan)}`;
  }
  const box = (
    <div
      role={str(props.ariaLabel) ? "group" : undefined}
      aria-label={str(props.ariaLabel)}
      className={cn(
        "min-w-0",
        grid ? "grid" : "flex",
        row || node.tag === "grid" ? "flex-row" : "flex-col",
        node.tag === "grid" && zone && "*:grow *:basis-40",
        shadow && "shadow-sm",
        className,
      )}
      style={style}
    >
      <ControlZoneContext.Provider value={zone}>
        <Nodes nodes={node.children} />
      </ControlZoneContext.Provider>
    </div>
  );
  return node.tag === "form" ? <UiFormScope node={node}>{box}</UiFormScope> : box;
}

/** Draw one node. A row, cell or item outside its table or list draws only its content. */
function UiNodeView({ node, inPlace = false }: { node: UiNode; inPlace?: boolean }) {
  const host = React.useContext(HostContext);
  const headerRow = React.useContext(HeaderRowContext);
  const stacked = React.useContext(StackedTableContext);
  const zone = React.useContext(ControlZoneContext);
  const indented = React.useContext(ZoneIndentContext);
  const open = React.useContext(OpenContext);
  if (node.kind === "text") return <span className="whitespace-pre-wrap">{node.text}</span>;
  if (zone && !KEEPS_PLACE.has(node.tag) && !showsSomething(node)) return null;
  const { children } = node;
  const props = withDefaults(node.tag, node.props);
  // Outside their parent these tags would make invalid DOM.
  if (!inPlace && ["tr", "th", "td", "list-item"].includes(node.tag))
    return <Nodes nodes={children} />;
  if (CONTAINERS.has(node.tag)) return <UiContainer node={node} />;
  const indents = zone && holdsControl(node);
  const flat = indents && indented;
  const keepIndent = (view: React.ReactElement) =>
    indents ? <ZoneIndentContext.Provider value>{view}</ZoneIndentContext.Provider> : view;
  switch (node.tag) {
    case "fragment":
      return <Nodes nodes={children} />;
    case "spacer": {
      // A spacer takes the free room of its box, and at least its minSize.
      const size = space(props.minSize);
      return (
        <div
          aria-hidden
          style={{ flex: "1 1 0%", ...(size ? { minWidth: size, minHeight: size } : {}) }}
        />
      );
    }
    case "divider": {
      // A wide gap beside a control could push it out of view, as for a box's gap.
      const { className, style } = dividerStyle(
        zone ? { ...props, spacing: Math.min(num(props.spacing, 1), MAX_ZONE_SPACE) } : props,
      );
      return <hr className={cn("w-full self-stretch", className)} style={style} />;
    }
    case "text":
    case "caption":
    case "label":
    case "title": {
      const level = node.tag === "title" ? 3 : headingLevel(props.headingLevel);
      // A clamp or a cut hides text, so only text with nothing but inline marks may take one.
      const inline = inlineOnly(node);
      // A div, not a p: a text may hold rows, tables and lists.
      return (
        <div
          role={level ? "heading" : undefined}
          aria-level={level}
          dir="auto"
          className={cn(
            "whitespace-pre-wrap",
            textClass(props),
            inline && truncateClass(props.truncate),
          )}
          style={inline ? clampStyle(props.maxLines) : undefined}
        >
          <Nodes nodes={children} />
        </div>
      );
    }
    case "bold":
      return (
        <strong className={weightClass(props.weight)}>
          <Nodes nodes={children} />
        </strong>
      );
    case "italic":
      return (
        <em>
          <Nodes nodes={children} />
        </em>
      );
    case "underline":
      return (
        <u>
          <Nodes nodes={children} />
        </u>
      );
    case "strikethrough":
      return (
        <s>
          <Nodes nodes={children} />
        </s>
      );
    case "blockquote":
      return keepIndent(
        <blockquote
          dir="auto"
          className={cn(
            // The border is the only bar: the md-root bar would cover a flat quote's content.
            "border-s-2 border-border text-muted-foreground before:hidden",
            // ps-0 beats the md-root quote padding, as ps-3 does.
            flat ? "ps-0" : "ps-3",
          )}
        >
          <Nodes nodes={children} />
        </blockquote>,
      );
    case "code": {
      const code = rawText(node);
      return code.includes("\n") ? (
        <pre
          dir="ltr"
          className="max-w-full overflow-x-auto rounded-lg bg-muted p-2 text-start font-mono text-xs"
        >
          {code}
        </pre>
      ) : (
        <code dir="ltr" className="rounded bg-muted px-1 font-mono text-[0.9em]">
          {code}
        </code>
      );
    }
    case "escape":
      return <span className="whitespace-pre-wrap">{rawText(node)}</span>;
    // Rendered markdown and math may draw outside their box (TeX can raise or overlap), so
    // they clip; beside a control they show as text, which takes only the room it shows.
    case "markdown":
      return host.renderMarkdown && !zone ? (
        <div className="min-w-0 overflow-hidden">{host.renderMarkdown(rawText(node))}</div>
      ) : (
        <div dir="auto" className="whitespace-pre-wrap">
          {rawText(node)}
        </div>
      );
    case "math": {
      // The TeX is the content, or the value prop when the content is empty.
      const tex = rawText(node) || (str(props.value) ?? "");
      // Half-typed TeX would flash parse errors, so it shows as code until it closes.
      return host.renderMath && node.closed && !zone ? (
        <div className="min-w-0 overflow-hidden">{host.renderMath(tex)}</div>
      ) : (
        <code dir="ltr">{tex}</code>
      );
    }
    case "link":
      return <UiLink node={node} />;
    case "stat":
      return keepIndent(
        <div
          className={cn("min-w-28 flex-1 rounded-lg border border-border py-2", !flat && "px-3")}
        >
          {str(props.label) && (
            <div dir="auto" className="text-xs text-muted-foreground">
              {str(props.label)}
            </div>
          )}
          <div dir="auto" className="text-lg font-semibold tabular-nums">
            {str(props.value) ?? <Nodes nodes={children} />}
          </div>
          {str(props.delta) && (
            <div dir="auto" className="text-xs text-muted-foreground tabular-nums">
              {str(props.delta)}
            </div>
          )}
        </div>,
      );
    case "table":
      // A wide table scrolls, and a scrolled-away field would still send; so a table with a
      // control draws each row as a wrapping line instead.
      if (holdsControl(node))
        return (
          <StackedTableContext.Provider value>
            <div className="flex min-w-0 flex-col gap-2 text-sm">
              <Nodes nodes={children} only={["tr"]} />
            </div>
          </StackedTableContext.Provider>
        );
      return (
        <StackedTableContext.Provider value={false}>
          <div className="max-w-full overflow-x-auto">
            <table className="text-sm">
              <tbody>
                <Nodes nodes={children} only={["tr"]} />
              </tbody>
            </table>
          </div>
        </StackedTableContext.Provider>
      );
    case "tr": {
      const cells = children.filter(
        (child) => child.kind === "element" && (child.tag === "th" || child.tag === "td"),
      );
      const headerRow = cells.every((cell) => cell.kind === "element" && cell.tag === "th");
      if (stacked)
        return (
          <div className="flex min-w-0 flex-row flex-wrap gap-x-3 gap-y-1">
            <Nodes nodes={children} only={["th", "td"]} />
          </div>
        );
      return (
        <tr>
          <HeaderRowContext.Provider value={headerRow}>
            <Nodes nodes={children} only={["th", "td"]} />
          </HeaderRowContext.Provider>
        </tr>
      );
    }
    case "th":
      if (stacked)
        return (
          <div dir="auto" className="min-w-0 font-medium">
            <Nodes nodes={children} />
          </div>
        );
      return (
        <th dir="auto" scope={headerRow ? "col" : "row"}>
          <Nodes nodes={children} />
        </th>
      );
    case "td":
      if (stacked)
        return (
          <div dir="auto" className="min-w-0">
            <Nodes nodes={children} />
          </div>
        );
      return (
        <td dir="auto">
          <Nodes nodes={children} />
        </td>
      );
    case "list": {
      const start = num(props.start, undefined);
      const marker = LIST_MARKER.find((name) => name === str(props.marker));
      const ordered =
        flag(props.ordered) || start !== undefined || marker === "number" || marker === "decimal";
      const List = ordered ? "ol" : "ul";
      const gap = space(props.gap);
      return keepIndent(
        <List
          dir="auto"
          start={ordered && start !== undefined ? Math.floor(start) : undefined}
          className={cn("my-0", flat && "list-inside ps-0", marker === "none" && "list-none ps-0")}
          style={gap ? { display: "flex", flexDirection: "column", gap } : undefined}
        >
          <Nodes nodes={children} only={["list-item"]} />
        </List>,
      );
    }
    case "list-item": {
      const label = str(props.label);
      const description = str(props.description);
      return (
        <li>
          {label && <div className="font-medium">{label}</div>}
          <Nodes nodes={children} />
          {description && <div className="text-muted-foreground text-[13px]">{description}</div>}
        </li>
      );
    }
    case "progress":
      return (
        <UiProgress label={str(props.label)} value={str(props.value)} max={num(props.max, 100)} />
      );
    case "badge":
      return (
        // A badge is inline, so it shows only its text.
        <Badge
          variant="outline"
          dir="auto"
          className={cn(
            "max-w-full whitespace-normal break-words",
            colorClass(str(props.color) ?? str(props.tone)),
          )}
        >
          {uiText(node)}
        </Badge>
      );
    case "loading": {
      const label = str(props.label);
      const size = LOADING_SIZE.find((name) => name === str(props.size)) ?? "sm";
      return (
        <div
          role="status"
          dir="auto"
          className="flex items-center gap-2 text-sm text-muted-foreground"
        >
          <Spinner size={size} />
          {label ?? <span className="sr-only">{msg("shared.agent.ui_loading")}</span>}
        </div>
      );
    }
    case "button":
      return <UiButton node={node} />;
    case "input":
    case "textarea":
    case "date-picker":
      return <UiTextField node={node} />;
    case "checkbox":
      return <UiCheckbox node={node} />;
    case "radio-group":
    case "select":
    case "segmented-control":
      // A choice with no options shows nothing, so its form must not send it.
      return options(props.options).length > 0 ? <UiChoice node={node} /> : null;
    case "slider":
      return <UiSlider node={node} />;
    case "chart":
    case "pie-chart":
      return <UiChart node={node} open={open} />;
  }
  return null;
}

/** True when `nodes` hold a chart element whose closing tag has not come yet. */
function hasOpenChart(nodes: readonly UiNode[]): boolean {
  return nodes.some(
    (node) =>
      node.kind === "element" &&
      (((node.tag === "chart" || node.tag === "pie-chart") && !node.closed) ||
        hasOpenChart(node.children)),
  );
}

// Elements that draw no child element: a control, inline text, raw text, or a prop value.
const NO_CHILD_ELEMENTS = new Set([
  ...CONTROLS,
  "badge",
  "code",
  "escape",
  "markdown",
  "math",
  "progress",
  "loading",
  "spacer",
  "divider",
  "chart",
  "pie-chart",
]);

/** True when `node` is a field that draws, so a form sends it. */
function isField(node: UiElement): boolean {
  if (!CONTROLS.has(node.tag) || node.tag === "button") return false;
  // A choice with no options draws nothing (see UiNodeView).
  if (["radio-group", "select", "segmented-control"].includes(node.tag))
    return options(withDefaults(node.tag, node.props).options).length > 0;
  return true;
}

/**
 * True when `node` draws a field that a form sends, in a place where it draws.
 *
 * It follows UiNodeView: a table draws only its rows, a row in a table only its cells, a list
 * only its items, and a stat with a value or a control draws no child element.
 *
 * Args:
 *   node: The element to check.
 *   inPlace: The element is in its table or list, so a row draws only its cells.
 *
 * Returns:
 *   Whether a field draws inside it.
 */
function holdsField(node: UiElement, inPlace = false): boolean {
  if (NO_CHILD_ELEMENTS.has(node.tag)) return false;
  if (node.tag === "stat" && str(node.props.value) !== undefined) return false;
  const only =
    node.tag === "table"
      ? ["tr"]
      : node.tag === "list"
        ? ["list-item"]
        : node.tag === "tr" && inPlace
          ? ["th", "td"]
          : undefined;
  return node.children.some(
    (child) =>
      child.kind === "element" &&
      (only === undefined || only.includes(child.tag)) &&
      (isField(child) || holdsField(child, only !== undefined)),
  );
}

/**
 * The nodes without buttons that only send their label, and without the boxes that held only
 * such buttons.
 *
 * A button that is not a copy button and not in a form with a field sent its label as the
 * user's next message: a suggestion chip. The composer's Tab suggestion is the chat's one
 * next-message suggestion (SKY-1328), and old chats still hold such buttons, so they drop
 * before they can send or count as a control.
 *
 * Args:
 *   nodes: The nodes to filter.
 *   inForm: The nodes are in a form that has a field.
 *   inGrid: The nodes are the cells of a grid.
 *
 * Returns:
 *   The nodes that stay.
 */
function withoutLooseButtons(nodes: UiNode[], inForm: boolean, inGrid = false): UiNode[] {
  return nodes.flatMap((node): UiNode[] => {
    if (node.kind === "text") return [node];
    if (node.tag === "button" && !inForm && !isCopyButton(node.props)) return [];
    const children = withoutLooseButtons(
      node.children,
      node.tag === "form" ? inForm || holdsField(node) : inForm,
      node.tag === "grid",
    );
    const kept = { ...node, children };
    // A grid keeps its empty cells in place, so it goes when no cell shows anything after
    // the drop; without this, it draws a bordered block of empty cells.
    const emptied =
      node.tag === "grid"
        ? showsSomething(node) && !showsSomething(kept)
        : children.length === 0 && node.children.length > 0 && !showsSomething(kept);
    // A cell, an item or the cell of a grid that still shows something keeps its place, and
    // an element that shows its props stays; any other box that held only dropped buttons
    // goes too.
    if (emptied && !KEEPS_PLACE.has(node.tag) && !inGrid) return [];
    return [kept];
  });
}

/**
 * Draw one ```ui block of a chat answer.
 *
 * Args:
 *   source: The block's markup, complete or still streaming.
 *   open: The block's fence is not closed yet, so more text may come.
 *   host: What the chat lends the block: markdown and math drawing, and its link rule.
 */
export function UiBlock({
  source,
  open,
  host,
}: {
  source: string;
  open: boolean;
  host?: UiBlockHost;
}) {
  const nodes = React.useMemo(
    () => withoutLooseButtons(parseUiBlock(source, open), false),
    [source, open],
  );
  const dir = React.useMemo(() => blockDir(nodes), [nodes]);
  // An unclosed chart element draws its own placeholder; a half-typed chart tag has no node.
  const pendingChart = open && !hasOpenChart(nodes) && chartPending(source);
  // A block that held only suggestion buttons must not leave an empty box behind. The parser
  // drops blank text, and withoutLooseButtons drops the boxes those buttons emptied.
  if (nodes.length === 0 && !pendingChart) return null;
  return (
    <HostContext.Provider value={host ?? NO_HOST}>
      <OpenContext.Provider value={open}>
        <div
          dir={dir}
          // Deep padding outside a form can still be wider than the chat; it scrolls here.
          className="my-3 flex max-w-full min-w-0 flex-col gap-2 overflow-x-auto rounded-xl border border-border p-3"
        >
          <Nodes nodes={nodes} />
          {pendingChart && <ChartPlaceholder />}
        </div>
      </OpenContext.Provider>
    </HostContext.Provider>
  );
}
