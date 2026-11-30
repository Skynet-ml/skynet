/**
 * The `component_view` description (SKY-1054): a typed JSON tree that the
 * host draws with the kit's components, with no generated code. The host
 * checks the whole tree before it draws anything. A bad tree gives one error
 * with its path, so the pane can send it to the agent. Nothing here imports
 * the app, so node's test runner can load this file.
 */

export const VIEW_VERSION = 1;

export const FIELD_FORMATS = ["text", "long_text", "json", "image_url"] as const;
export type FieldFormat = (typeof FIELD_FORMATS)[number];

export const CONTROL_KINDS = ["single", "multi", "text", "number", "yes_no"] as const;
export type ControlKind = (typeof CONTROL_KINDS)[number];

export const COMPONENT_TYPES = [
  "group",
  "row_viewer",
  "label_controls",
  "progress",
  "filter_bar",
  "data_table",
  "ai_help",
  "judge",
] as const;
export type ComponentType = (typeof COMPONENT_TYPES)[number];

export interface ViewField {
  column: string;
  format: FieldFormat;
  label?: string;
}

export interface LabelControl {
  column: string;
  control: ControlKind;
  label?: string;
  /** The choices of a single or multi control. */
  options?: string[];
  /** The range of a number control. */
  min?: number;
  max?: number;
}

export interface GroupNode {
  type: "group";
  /** "row" puts the children side by side on a wide pane; a phone always stacks them. */
  direction: "row" | "column";
  children: ViewNode[];
}
export interface RowViewerNode {
  type: "row_viewer";
  /** No fields: every column that no control writes, as text. */
  fields?: ViewField[];
}
export interface LabelControlsNode {
  type: "label_controls";
  controls: LabelControl[];
}
export interface ProgressNode {
  type: "progress";
}
export interface FilterBarNode {
  type: "filter_bar";
}
export interface DataTableNode {
  type: "data_table";
  /** No columns: every column of the dataset. */
  columns?: string[];
  page_size: number;
}
export interface AiHelpNode {
  type: "ai_help";
  model: string;
  /** Extra guidance for the model, written by the agent. */
  instructions?: string;
}
export interface JudgeNode {
  type: "judge";
  model: string;
  /** The first judge prompt; the user edits it in the view. */
  prompt?: string;
  /** How many labeled rows a test uses. */
  sample_size: number;
}

export type ViewNode =
  | GroupNode
  | RowViewerNode
  | LabelControlsNode
  | ProgressNode
  | FilterBarNode
  | DataTableNode
  | AiHelpNode
  | JudgeNode;

export interface ComponentViewSpec {
  version: typeof VIEW_VERSION;
  title?: string;
  /** The column that says a row is labeled; by default the first control's column. */
  label_column: string;
  children: ViewNode[];
  /** Every control of the view, in tree order. */
  controls: LabelControl[];
}

export type ViewErrorCode =
  | "json"
  | "not_object"
  | "version"
  | "unknown_component"
  | "unknown_prop"
  | "missing_prop"
  | "bad_prop"
  | "duplicate_column"
  | "no_controls"
  | "too_large";

export interface ViewError {
  code: ViewErrorCode;
  /** Where in the tree, as a JSON path such as `children[1].controls[0].options`. */
  path: string;
  /** The unknown component type or prop name, when there is one. */
  name?: string;
}

export type ParsedView = { ok: true; view: ComponentViewSpec } | { ok: false; error: ViewError };

const MAX_DEPTH = 8;
const MAX_NODES = 200;
const MAX_OPTIONS = 50;
const MAX_TEXT = 255;
const MAX_INSTRUCTIONS = 20_000;
const MAX_PAGE_SIZE = 200;
const MAX_SAMPLE = 100;
// No list (children, controls, fields, columns) is longer; the node limit does not count fields or columns.
const MAX_LIST = 200;
const DEFAULT_PAGE_SIZE = 25;
const DEFAULT_SAMPLE = 20;

type Obj = Record<string, unknown>;

class Invalid extends Error {
  readonly detail: ViewError;

  constructor(detail: ViewError) {
    super(detail.code);
    this.detail = detail;
  }
}

function fail(code: ViewErrorCode, path: string, name?: string): never {
  throw new Invalid(name === undefined ? { code, path } : { code, path, name });
}

function isObj(value: unknown): value is Obj {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function only(node: Obj, keys: readonly string[], path: string): void {
  for (const key of Object.keys(node)) if (!keys.includes(key)) fail("unknown_prop", path, key);
}

function text(node: Obj, key: string, path: string, required: true, max?: number): string;
function text(node: Obj, key: string, path: string, required: false, max?: number): string | undefined;
function text(node: Obj, key: string, path: string, required: boolean, max = MAX_TEXT): string | undefined {
  const value = node[key];
  if (value === undefined) return required ? fail("missing_prop", path, key) : undefined;
  if (typeof value !== "string" || !value.trim() || value.length > max) fail("bad_prop", `${path}.${key}`);
  return value;
}

function int(node: Obj, key: string, path: string, min: number, max: number, fallback: number): number {
  const value = node[key];
  if (value === undefined) return fallback;
  if (!Number.isInteger(value) || (value as number) < min || (value as number) > max) fail("bad_prop", `${path}.${key}`);
  return value as number;
}

function num(node: Obj, key: string, path: string): number | undefined {
  const value = node[key];
  if (value === undefined) return undefined;
  if (typeof value !== "number" || !Number.isFinite(value)) fail("bad_prop", `${path}.${key}`);
  return value;
}

function list(node: Obj, key: string, path: string, required: boolean): unknown[] | undefined {
  const value = node[key];
  if (value === undefined) return required ? fail("missing_prop", path, key) : undefined;
  if (!Array.isArray(value) || value.length === 0 || value.length > MAX_LIST) fail("bad_prop", `${path}.${key}`);
  return value;
}

function oneOf<T extends string>(node: Obj, key: string, path: string, allowed: readonly T[], fallback?: T): T {
  const value = node[key];
  if (value === undefined) return fallback ?? fail("missing_prop", path, key);
  if (typeof value !== "string" || !allowed.includes(value as T)) fail("bad_prop", `${path}.${key}`);
  return value as T;
}

function texts(values: unknown[], path: string): string[] {
  const seen = new Set<string>();
  return values.map((value, i) => {
    if (typeof value !== "string" || !value.trim() || value.length > MAX_TEXT || seen.has(value)) {
      fail("bad_prop", `${path}[${i}]`);
    }
    seen.add(value);
    return value;
  });
}

function field(value: unknown, path: string): ViewField {
  if (!isObj(value)) fail("not_object", path);
  only(value, ["column", "format", "label"], path);
  const out: ViewField = { column: text(value, "column", path, true), format: oneOf(value, "format", path, FIELD_FORMATS, "text") };
  const label = text(value, "label", path, false);
  if (label !== undefined) out.label = label;
  return out;
}

function control(value: unknown, path: string): LabelControl {
  if (!isObj(value)) fail("not_object", path);
  only(value, ["column", "control", "label", "options", "min", "max"], path);
  const kind = oneOf(value, "control", path, CONTROL_KINDS);
  const out: LabelControl = { column: text(value, "column", path, true), control: kind };
  const label = text(value, "label", path, false);
  if (label !== undefined) out.label = label;
  const choice = kind === "single" || kind === "multi";
  const options = list(value, "options", path, choice);
  if (options && !choice) fail("unknown_prop", path, "options");
  if (options) {
    if (options.length > MAX_OPTIONS) fail("bad_prop", `${path}.options`);
    out.options = texts(options, `${path}.options`);
  }
  const min = num(value, "min", path);
  const max = num(value, "max", path);
  if ((min !== undefined || max !== undefined) && kind !== "number") {
    fail("unknown_prop", path, min !== undefined ? "min" : "max");
  }
  if (min !== undefined && max !== undefined && min > max) fail("bad_prop", `${path}.max`);
  if (min !== undefined) out.min = min;
  if (max !== undefined) out.max = max;
  return out;
}

interface Walk {
  nodes: number;
  controls: LabelControl[];
  paths: Map<string, string>;
}

function node(value: unknown, path: string, depth: number, walk: Walk): ViewNode {
  if (depth > MAX_DEPTH || ++walk.nodes > MAX_NODES) fail("too_large", path);
  if (!isObj(value)) fail("not_object", path);
  const type = value.type;
  if (type === undefined) fail("missing_prop", path, "type");
  if (typeof type !== "string" || !(COMPONENT_TYPES as readonly string[]).includes(type)) {
    fail("unknown_component", `${path}.type`, typeof type === "string" ? type.slice(0, MAX_TEXT) : String(type));
  }
  switch (type as ComponentType) {
    case "group": {
      only(value, ["type", "direction", "children"], path);
      const direction = oneOf(value, "direction", path, ["row", "column"] as const, "column");
      const children = list(value, "children", path, true)!;
      return {
        type: "group",
        direction,
        children: children.map((child, i) => node(child, `${path}.children[${i}]`, depth + 1, walk)),
      };
    }
    case "row_viewer": {
      only(value, ["type", "fields"], path);
      const fields = list(value, "fields", path, false);
      if (!fields) return { type: "row_viewer" };
      const seen = new Set<string>();
      return {
        type: "row_viewer",
        fields: fields.map((f, i) => {
          const at = `${path}.fields[${i}]`;
          const out = field(f, at);
          if (seen.has(out.column)) fail("bad_prop", `${at}.column`);
          seen.add(out.column);
          return out;
        }),
      };
    }
    case "label_controls": {
      only(value, ["type", "controls"], path);
      const controls = list(value, "controls", path, true)!.map((c, i) => {
        const at = `${path}.controls[${i}]`;
        const out = control(c, at);
        // Two controls on one column would overwrite each other's saves.
        if (walk.paths.has(out.column)) fail("duplicate_column", `${at}.column`, out.column);
        walk.paths.set(out.column, at);
        return out;
      });
      walk.controls.push(...controls);
      return { type: "label_controls", controls };
    }
    case "progress":
      only(value, ["type"], path);
      return { type: "progress" };
    case "filter_bar":
      only(value, ["type"], path);
      return { type: "filter_bar" };
    case "data_table": {
      only(value, ["type", "columns", "page_size"], path);
      const columns = list(value, "columns", path, false);
      const out: DataTableNode = {
        type: "data_table",
        page_size: int(value, "page_size", path, 1, MAX_PAGE_SIZE, DEFAULT_PAGE_SIZE),
      };
      if (columns) out.columns = texts(columns, `${path}.columns`);
      return out;
    }
    case "ai_help": {
      only(value, ["type", "model", "instructions"], path);
      const out: AiHelpNode = { type: "ai_help", model: text(value, "model", path, true) };
      const instructions = text(value, "instructions", path, false, MAX_INSTRUCTIONS);
      if (instructions !== undefined) out.instructions = instructions;
      return out;
    }
    case "judge": {
      only(value, ["type", "model", "prompt", "sample_size"], path);
      const out: JudgeNode = {
        type: "judge",
        model: text(value, "model", path, true),
        sample_size: int(value, "sample_size", path, 1, MAX_SAMPLE, DEFAULT_SAMPLE),
      };
      const prompt = text(value, "prompt", path, false, MAX_INSTRUCTIONS);
      if (prompt !== undefined) out.prompt = prompt;
      return out;
    }
  }
}

function needsControls(nodes: ViewNode[]): boolean {
  return nodes.some((n) =>
    n.type === "group" ? needsControls(n.children) : n.type === "ai_help" || n.type === "judge" || n.type === "progress",
  );
}

/**
 * Check a `component_view` artifact's text against the kit's schema.
 *
 * Args:
 *   content: The artifact's text, a JSON object.
 *
 * Returns:
 *   The checked view with its defaults filled in, or the first error with its path.
 */
export function parseComponentView(content: string): ParsedView {
  let raw: unknown;
  try {
    raw = JSON.parse(content);
  } catch {
    return { ok: false, error: { code: "json", path: "$" } };
  }
  try {
    if (!isObj(raw)) fail("not_object", "$");
    only(raw, ["version", "title", "label_column", "children"], "$");
    if (raw.version !== undefined && raw.version !== VIEW_VERSION) fail("version", "$.version");
    const walk: Walk = { nodes: 0, controls: [], paths: new Map() };
    const children = list(raw, "children", "$", true)!.map((child, i) => node(child, `$.children[${i}]`, 1, walk));
    const title = text(raw, "title", "$", false);
    const labelColumn = text(raw, "label_column", "$", false);
    if (walk.controls.length === 0 && needsControls(children)) fail("no_controls", "$.children");
    if (labelColumn !== undefined && !walk.paths.has(labelColumn)) fail("bad_prop", "$.label_column");
    const view: ComponentViewSpec = {
      version: VIEW_VERSION,
      label_column: labelColumn ?? walk.controls[0]?.column ?? "",
      children,
      controls: walk.controls,
    };
    if (title !== undefined) view.title = title;
    return { ok: true, view };
  } catch (error) {
    if (error instanceof Invalid) return { ok: false, error: error.detail };
    throw error;
  }
}

/**
 * Say whether a cell holds a label.
 *
 * Args:
 *   value: The cell's value.
 *
 * Returns:
 *   False for a missing value, null, an empty or blank string and an empty list.
 */
export function hasValue(value: unknown): boolean {
  if (value === undefined || value === null) return false;
  if (typeof value === "string") return value.trim() !== "";
  if (Array.isArray(value)) return value.length > 0;
  return true;
}

/**
 * Read a multi choice cell as a list.
 *
 * Args:
 *   value: The cell's value: a list, a JSON list in text, or one value.
 *
 * Returns:
 *   The list; empty for a missing value, null or blank text.
 */
export function listOf(value: unknown): unknown[] {
  if (Array.isArray(value)) return value;
  if (value === undefined || value === null) return [];
  if (typeof value !== "string") return [value];
  const text = value.trim();
  if (!text) return [];
  if (text.startsWith("[")) {
    try {
      const parsed: unknown = JSON.parse(text);
      if (Array.isArray(parsed)) return parsed;
    } catch {
      // Text that only starts like a list is one value.
    }
  }
  return [value];
}

/**
 * Turn a model's answer into values for the view's controls.
 *
 * Args:
 *   text: The model's answer; the text from its first "{" to its last "}" must be one JSON object.
 *   controls: The controls the values are for.
 *
 * Returns:
 *   The valid value of each control the answer has; a value that a control
 *   cannot hold is left out.
 */
export function readSuggestion(text: string, controls: readonly LabelControl[]): Record<string, unknown> {
  const start = text.indexOf("{");
  const end = text.lastIndexOf("}");
  if (start < 0 || end <= start) return {};
  let parsed: unknown;
  try {
    parsed = JSON.parse(text.slice(start, end + 1));
  } catch {
    return {};
  }
  if (!isObj(parsed)) return {};
  // Own keys only, so a column such as "__proto__" or "toString" stays a plain key.
  const out: Array<[string, unknown]> = [];
  for (const c of controls) {
    const value = Object.hasOwn(parsed, c.column) ? coerce(parsed[c.column], c) : undefined;
    if (value !== undefined) out.push([c.column, value]);
  }
  return Object.fromEntries(out);
}

/**
 * Fit a value to one control, or reject it.
 *
 * Args:
 *   value: The value from the model or the dataset.
 *   c: The control.
 *
 * Returns:
 *   The value in the control's form, or undefined when the control cannot hold it.
 */
export function coerce(value: unknown, c: LabelControl): unknown {
  switch (c.control) {
    case "single":
      return typeof value === "string" && c.options?.includes(value) ? value : undefined;
    case "multi": {
      const list = listOf(value);
      const picked = c.options?.filter((o) => list.includes(o)) ?? [];
      return picked.length === list.length && picked.length > 0 ? picked : undefined;
    }
    case "yes_no":
      if (typeof value === "boolean") return value;
      if (value === "yes" || value === "true") return true;
      if (value === "no" || value === "false") return false;
      return undefined;
    case "number": {
      const n = typeof value === "string" && value.trim() ? Number(value) : value;
      if (typeof n !== "number" || !Number.isFinite(n)) return undefined;
      if ((c.min !== undefined && n < c.min) || (c.max !== undefined && n > c.max)) return undefined;
      return n;
    }
    case "text":
      return typeof value === "string" && value.trim() ? value : undefined;
  }
}
