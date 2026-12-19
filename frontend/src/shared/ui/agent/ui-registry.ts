/**
 * The elements a chat answer's ```ui block may use, with the props each one reads
 * and the value a prop takes when the block leaves it out.
 *
 * The parser drops every tag and prop that is not in this table, so it is the
 * whole surface that model text can reach.
 */

/** A prop value: what a quoted string, a bare name or a `{literal}` reads as. */
export type UiValue = string | number | boolean | null | UiValue[] | { [key: string]: UiValue };

const LAYOUT = [
  "align",
  "justify",
  "gap",
  "padding",
  "wrap",
  "flex",
  "width",
  "height",
  "minWidth",
  "maxWidth",
  "minHeight",
  "maxHeight",
  "aspectRatio",
  "background",
  "border",
  "radius",
  "scrollable",
  "ariaLabel",
] as const;

const TEXT_STYLE = ["color", "tone", "size", "weight", "align", "maxLines"] as const;

const FIELD = ["name", "label", "defaultValue"] as const;

interface UiElementSpec {
  props: readonly string[];
  defaults?: Readonly<Record<string, UiValue>>;
  /** The content is literal text up to the matching closing tag: no tags inside. */
  raw?: boolean;
}

/** Each element the chat draws. The keys are the canonical tag names. */
export const UI_ELEMENTS = {
  box: { props: [...LAYOUT, "direction"], defaults: { direction: "col", gap: 2 } },
  col: { props: LAYOUT, defaults: { gap: 2 } },
  row: { props: LAYOUT, defaults: { gap: 2, align: "center", wrap: true } },
  // The first ui block version used stack for a column; old chats still draw it.
  stack: { props: LAYOUT, defaults: { gap: 2 } },
  card: {
    props: LAYOUT,
    defaults: { gap: 3, padding: 4, radius: "lg", border: true, background: "surface" },
  },
  grid: { props: [...LAYOUT, "columns"], defaults: { columns: 2, gap: 2 } },
  "grid-item": { props: [...LAYOUT, "span"], defaults: { span: 1 } },
  spacer: { props: ["size"] },
  divider: { props: [] },
  form: { props: LAYOUT, defaults: { gap: 3 } },
  fragment: { props: [] },
  text: { props: TEXT_STYLE },
  title: { props: TEXT_STYLE, defaults: { size: "lg", weight: "semibold" } },
  caption: { props: TEXT_STYLE, defaults: { size: "sm", color: "secondary" } },
  label: { props: TEXT_STYLE, defaults: { size: "sm", weight: "medium" } },
  bold: { props: [] },
  italic: { props: [] },
  underline: { props: [] },
  strikethrough: { props: [] },
  blockquote: { props: [] },
  code: { props: [], raw: true },
  escape: { props: [], raw: true },
  markdown: { props: [], raw: true },
  math: { props: [], raw: true },
  link: { props: ["href"] },
  list: { props: ["ordered"] },
  "list-item": { props: [] },
  stat: { props: ["label", "value", "delta"] },
  progress: { props: ["label", "value", "max"], defaults: { max: 100 } },
  badge: { props: ["tone", "color"] },
  table: { props: [] },
  tr: { props: [] },
  th: { props: [] },
  td: { props: [] },
  button: { props: ["copy", "variant", "label"], defaults: { variant: "outline" } },
  input: { props: [...FIELD, "placeholder", "type"], defaults: { type: "text" } },
  textarea: { props: [...FIELD, "placeholder", "rows"], defaults: { rows: 3 } },
  checkbox: { props: FIELD, defaults: { defaultValue: false } },
  "radio-group": { props: [...FIELD, "options"], defaults: { options: [] } },
  select: { props: [...FIELD, "options"], defaults: { options: [] } },
  slider: { props: [...FIELD, "min", "max", "step"], defaults: { min: 0, max: 100, step: 1 } },
  "segmented-control": { props: [...FIELD, "options"], defaults: { options: [] } },
  "date-picker": { props: [...FIELD, "min", "max"] },
  loading: { props: ["label"] },
} as const satisfies Record<string, UiElementSpec>;

export type UiTag = keyof typeof UI_ELEMENTS;

/** Other names that models write for an element, mapped to the canonical name. */
const ALIASES: Readonly<Record<string, UiTag>> = {
  b: "bold",
  strong: "bold",
  em: "italic",
  i: "italic",
  u: "underline",
  s: "strikethrough",
  del: "strikethrough",
  strike: "strikethrough",
  item: "list-item",
  li: "list-item",
  hr: "divider",
};

// A null prototype, so "constructor" or "__proto__" is never a known name.
const TAGS: Readonly<Record<string, UiTag>> = Object.assign(
  Object.create(null) as Record<string, UiTag>,
  Object.fromEntries(Object.keys(UI_ELEMENTS).map((tag) => [tag, tag as UiTag])),
  ALIASES,
);

/** The canonical tag for `name` in any case, or null when the chat does not draw it. */
export function canonicalTag(name: string): UiTag | null {
  return TAGS[name.toLowerCase()] ?? null;
}

/** The form a prop name is matched in: any case, with or without dashes and underscores. */
const fold = (name: string) => name.toLowerCase().replace(/[-_]/g, "");

const PROPS: Readonly<Record<string, Readonly<Record<string, string>>>> = Object.fromEntries(
  Object.entries(UI_ELEMENTS).map(([tag, spec]) => [
    tag,
    Object.assign(
      Object.create(null) as Record<string, string>,
      Object.fromEntries((spec.props as readonly string[]).map((p) => [fold(p), p])),
    ),
  ]),
);

/** The canonical name of prop `name` on `tag`, or null when `tag` does not read it. */
export function canonicalProp(tag: UiTag, name: string): string | null {
  return PROPS[tag]?.[fold(name)] ?? null;
}

/** Whether the content of `tag` is literal text up to its closing tag. */
export function isRawTag(tag: UiTag): boolean {
  const spec: UiElementSpec = UI_ELEMENTS[tag];
  return spec.raw === true;
}

/** The props of an element with its defaults filled in; a prop the source sets wins. */
export function withDefaults(
  tag: UiTag,
  props: Readonly<Record<string, UiValue>>,
): Record<string, UiValue> {
  const spec: UiElementSpec = UI_ELEMENTS[tag];
  return { ...spec.defaults, ...props };
}

/** A prop as text: a string as is, a number written out; anything else is undefined. */
export function str(value: UiValue | undefined): string | undefined {
  return typeof value === "string" ? value : typeof value === "number" ? String(value) : undefined;
}

/**
 * A prop as a finite number, or `fallback`.
 *
 * Models often quote numbers (`gap="2"`), so a numeric string counts too.
 */
export function num<T>(value: UiValue | undefined, fallback: T): number | T {
  const parsed =
    typeof value === "number"
      ? value
      : typeof value === "string" && value.trim() !== ""
        ? Number(value)
        : NaN;
  return Number.isFinite(parsed) ? parsed : fallback;
}

/** A prop as an on or off flag: bare, `{true}` and `"true"` are on. */
export function flag(value: UiValue | undefined): boolean {
  return value === true || value === "true";
}
