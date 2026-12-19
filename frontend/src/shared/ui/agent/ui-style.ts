/**
 * Turns a ui element's style props into class names and a small inline style.
 *
 * Model text never reaches CSS as typed: a token maps to a fixed class, and a
 * free size must be a number or a plain length. Anything else drops. Spacing and
 * alignment use logical sides, so a block mirrors in a right-to-left chat.
 */

import type * as React from "react";

// @ts-expect-error TS5097: node strip-types tests need the .ts extension.
import { flag, num, type UiValue } from "./ui-registry.ts";

/** One step of the gap and padding scale, in rem; the scale runs from 0 to 16. */
const SPACE_STEP = 0.25;

/** A gap or padding step as a CSS length, or undefined when `value` is not a step. */
export function space(value: UiValue | undefined): string | undefined {
  const step = num(value, undefined);
  return step === undefined ? undefined : `${Math.max(0, Math.min(16, step)) * SPACE_STEP}rem`;
}

const LENGTH = /^(?:\d{1,5}(?:\.\d{1,3})?)(?:px|rem|em|%|ch)$/;

/** A width or height as a CSS length: a number is pixels; "full" fills its parent. */
export function length(value: UiValue | undefined): string | undefined {
  if (typeof value === "number")
    return Number.isFinite(value) && value >= 0 ? `${value}px` : undefined;
  if (typeof value !== "string") return undefined;
  if (value === "full") return "100%";
  if (value === "auto" || value === "fit-content") return value;
  return LENGTH.test(value) ? value : undefined;
}

export const ALIGN: Record<string, string> = {
  start: "flex-start",
  center: "center",
  end: "flex-end",
  stretch: "stretch",
  baseline: "baseline",
};

export const JUSTIFY: Record<string, string> = {
  start: "flex-start",
  center: "center",
  end: "flex-end",
  between: "space-between",
  around: "space-around",
  evenly: "space-evenly",
  stretch: "stretch",
};

export const BACKGROUND: Record<string, string> = {
  surface: "bg-card",
  "surface-secondary": "bg-muted/50",
  "surface-tertiary": "bg-muted",
  transparent: "bg-transparent",
  primary: "bg-primary/10",
  success: "bg-[var(--success)]/10",
  warning: "bg-[var(--warning)]/10",
  danger: "bg-destructive/10",
};

export const RADIUS: Record<string, string> = {
  none: "rounded-none",
  xs: "rounded-xs",
  sm: "rounded-sm",
  md: "rounded-md",
  lg: "rounded-lg",
  xl: "rounded-xl",
  "2xl": "rounded-2xl",
  "3xl": "rounded-3xl",
  "4xl": "rounded-4xl",
  full: "rounded-full",
};

/** Text colors. The first version's `tone` values are here too. */
export const COLOR: Record<string, string> = {
  primary: "text-foreground",
  secondary: "text-muted-foreground",
  tertiary: "text-muted-foreground/75",
  muted: "text-muted-foreground",
  success: "text-[var(--success)]",
  warning: "text-[var(--warning)]",
  danger: "text-destructive",
};

/** Text sizes; md is the size of chat text. */
export const SIZE: Record<string, string> = {
  "3xs": "text-[10px]",
  "2xs": "text-[11px]",
  xs: "text-xs",
  sm: "text-[13px]",
  md: "text-sm",
  lg: "text-base",
  xl: "text-lg",
  "2xl": "text-xl",
  "3xl": "text-2xl",
};

export const WEIGHT: Record<string, string> = {
  light: "font-light",
  normal: "font-normal",
  medium: "font-medium",
  semibold: "font-semibold",
  bold: "font-bold",
};

export const TEXT_ALIGN: Record<string, string> = {
  start: "text-start",
  center: "text-center",
  end: "text-end",
};

/** The class that `value` maps to in `table`; an unknown or non-string value maps to none. */
function token(table: Record<string, string>, value: UiValue | undefined): string | undefined {
  return typeof value === "string" && Object.hasOwn(table, value) ? table[value] : undefined;
}

// A box smaller than this could hide a form field, which its form still sends: a scroll box
// clips it, and any other box lets the next sibling draw over it.
const MIN_BOX_SIZE_PX = 64;
const MIN_BOX_PERCENT = 25;

// A ch is about half an em in the chat font, so 8 px is a safe estimate for the minimum.
const PX_PER_UNIT: Readonly<Record<string, number>> = { px: 1, ch: 8, rem: 16, em: 16 };

/** A box size that keeps its content in view: auto, fit-content, 25% and up, or 64 px and up. */
function boxSize(value: UiValue | undefined): string | undefined {
  const css = length(value);
  if (css === undefined || css === "auto" || css === "fit-content") return css;
  const match = /^([\d.]+)(px|rem|em|%|ch)$/.exec(css);
  if (!match) return undefined;
  const amount = Number(match[1]);
  if (match[2] === "%") return amount >= MIN_BOX_PERCENT ? css : undefined;
  return amount * PX_PER_UNIT[match[2]!]! >= MIN_BOX_SIZE_PX ? css : undefined;
}

// A box taller than this pushes what comes after it, which may be a button, out of view.
const MAX_BOX_HEIGHT = "80vh";

/** Keep a set height within one screen. */
function inScreen(css: string | undefined): string | undefined {
  if (css === undefined || css === "auto" || css === "fit-content") return css;
  return `min(${css}, ${MAX_BOX_HEIGHT})`;
}

/** Keep a set width within the chat column, which a wider box would scroll sideways. */
function inColumn(css: string | undefined): string | undefined {
  if (css === undefined || css === "auto" || css === "fit-content" || css === "100%") return css;
  return `min(${css}, 100%)`;
}

// A ratio past these bounds makes a box too flat or too thin to show its content.
const MAX_ASPECT = 4;

/** An aspect ratio as CSS, or undefined when it is not a ratio between 1/4 and 4. */
function aspectRatio(value: UiValue | undefined): string | undefined {
  let ratio = typeof value === "number" ? value : NaN;
  if (typeof value === "string") {
    const match = /^(\d{1,4})\s*\/\s*(\d{1,4})$/.exec(value);
    if (match) ratio = Number(match[1]) / Number(match[2]);
  }
  if (!(ratio >= 1 / MAX_ASPECT && ratio <= MAX_ASPECT)) return undefined;
  return typeof value === "string" ? value : String(ratio);
}

/**
 * The classes and inline style of a container.
 *
 * Args:
 *   props: The element's props, with defaults filled in.
 *
 * Returns:
 *   Class names for the token props, and an inline style for the sizes and spacing.
 */
export function boxStyle(props: Readonly<Record<string, UiValue>>): {
  className: string;
  style: React.CSSProperties;
} {
  const scrollable = flag(props.scrollable);
  const style: React.CSSProperties = {
    gap: space(props.gap),
    rowGap: space(props.rowGap),
    columnGap: space(props.columnGap),
    padding: space(props.padding),
    alignItems: token(ALIGN, props.align),
    justifyContent: token(JUSTIFY, props.justify),
    width: inColumn(boxSize(props.width)),
    height: inScreen(boxSize(props.height)),
    minWidth: inColumn(length(props.minWidth)),
    maxWidth: boxSize(props.maxWidth),
    minHeight: inScreen(length(props.minHeight)),
    maxHeight: boxSize(props.maxHeight),
  };
  // A flex of 0 with a zero basis would shrink the box below its content.
  const flex = num(props.flex, 0);
  if (flex >= 1 && flex <= 12) style.flex = `${flex} ${flex} 0%`;
  // A scroll box keeps the height its content needs; a ratio could squash it.
  if (!scrollable) style.aspectRatio = aspectRatio(props.aspectRatio);
  const classes = [
    flag(props.wrap) && "flex-wrap",
    flag(props.border) && "border border-border",
    token(BACKGROUND, props.background),
    token(RADIUS, props.radius),
    // A box smaller than its content would spill it over the box before, which may hold a field.
    scrollable
      ? "overflow-auto"
      : (flag(props.clip) ||
          (style.width ??
            style.height ??
            style.maxWidth ??
            style.maxHeight ??
            style.aspectRatio) !== undefined) &&
        "overflow-clip",
  ];
  return { className: classes.filter(Boolean).join(" "), style: dropUndefined(style) };
}

/** The text size of each heading level; levels past 4 draw as small as level 4. */
const HEADING_SIZE = ["xl", "lg", "md", "sm", "sm", "sm"];

/** The heading level 1 to 6 that `value` names, or undefined. */
export function headingLevel(value: UiValue | undefined): number | undefined {
  const level = num(value, 0);
  return Number.isInteger(level) && level >= 1 && level <= 6 ? level : undefined;
}

/**
 * The classes of a text element: color (or the old tone), size, weight, alignment and marks.
 *
 * A heading level sets the size when the element sets none, and `strong` is semibold when
 * it sets no weight.
 */
export function textClass(props: Readonly<Record<string, UiValue>>): string {
  const level = headingLevel(props.headingLevel);
  return [
    token(COLOR, props.color) ?? token(COLOR, props.tone),
    token(SIZE, props.size) ?? (level ? SIZE[HEADING_SIZE[level - 1]!] : undefined),
    token(WEIGHT, props.weight) ?? (flag(props.strong) ? WEIGHT.semibold : undefined),
    token(TEXT_ALIGN, props.textAlign),
    flag(props.italic) && "italic",
    flag(props.underline) && "underline",
    flag(props.lineThrough) && "line-through",
    flag(props.tabularNums) && "tabular-nums",
  ]
    .filter(Boolean)
    .join(" ");
}

/** The font weight class of a `bold` element; semibold when it sets no known weight. */
export function weightClass(value: UiValue | undefined): string {
  return token(WEIGHT, value) ?? WEIGHT.semibold!;
}

/** The class a text gets for `truncate`: one line that ends in an ellipsis. */
export function truncateClass(value: UiValue | undefined): string | undefined {
  return flag(value) ? "truncate whitespace-nowrap" : undefined;
}

/** A ui button's variants, as the button primitive's variants. */
export const BUTTON_VARIANT = {
  solid: "default",
  soft: "secondary",
  outline: "outline",
  ghost: "ghost",
  danger: "destructive",
} as const;

/** A ui button's sizes, as the button primitive's sizes. */
export const BUTTON_SIZE = { xs: "xs", sm: "sm", md: "default", lg: "lg" } as const;

/** The list markers: number and decimal number the items, and none hides the marker. */
export const LIST_MARKER = ["number", "decimal", "none"] as const;

/** The spinner sizes of a loading element; any other size draws sm. */
export const LOADING_SIZE = ["xs", "sm", "md", "lg"] as const;

/** A divider's line color. */
export const LINE_COLOR: Record<string, string> = {
  default: "border-border",
  subtle: "border-border/50",
  strong: "border-foreground/40",
  primary: "border-primary",
  danger: "border-destructive",
};

/**
 * The class and style of a divider: its color, its thickness of 1 to 4 px, and the space
 * above and below it as a step of the gap scale.
 */
export function dividerStyle(props: Readonly<Record<string, UiValue>>): {
  className: string;
  style: React.CSSProperties;
} {
  const thickness = Math.max(1, Math.min(4, Math.round(num(props.size, 1))));
  return {
    className: token(LINE_COLOR, props.color) ?? LINE_COLOR.default!,
    style: { borderTopWidth: `${thickness}px`, marginBlock: space(props.spacing) ?? "0.25rem" },
  };
}

/** The inline style that clamps a text to `maxLines` lines, when set. */
export function clampStyle(maxLines: UiValue | undefined): React.CSSProperties | undefined {
  const lines = num(maxLines, 0);
  if (lines < 1 || lines > 40) return undefined;
  return {
    display: "-webkit-box",
    WebkitBoxOrient: "vertical",
    WebkitLineClamp: Math.floor(lines),
    overflow: "hidden",
  };
}

/** `style` without its unset keys, so React renders no empty declarations. */
function dropUndefined(style: React.CSSProperties): React.CSSProperties {
  return Object.fromEntries(Object.entries(style).filter(([, v]) => v !== undefined));
}
