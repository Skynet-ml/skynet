/** Reads the text and the elements of a window through macOS accessibility, for a capture that also tells what the window says. */
import { runScript, type ScreenWindow } from "./capture-windows";

/** The most text that one picture carries, as in T3 Code. */
export const MAX_CHARS = 32_000;
/** A window with more elements than this gives its first part. */
export const MAX_ELEMENTS = 4_000;
/** Some apps give a tree with a loop, so the depth has a limit. The server refuses a deeper tree. */
export const MAX_DEPTH = 100;
/** The most characters of a tree as JSON, as in T3 Code. */
const MAX_TREE_CHARS = 32_000;
/** The script stops by itself before the process limit, so a slow app still gives a part. */
export const READ_MS = 2_500;
const LIMIT_MS = 3_000;

export interface WindowText {
  text: string;
  /** The window has more text than this. */
  truncated: boolean;
  tree?: WindowTree;
}

type Bounds = NonNullable<ScreenWindow["bounds"]>;

/** One element of a window. `bounds` are pixels of the picture; without them the place is not known. */
export interface WindowElement {
  role: string;
  name?: string;
  value?: string;
  description?: string;
  bounds?: Bounds;
  children: WindowElement[];
}

export interface WindowTree {
  imageSize: { width: number; height: number };
  /** The window has more elements than this. */
  truncated: boolean;
  root: WindowElement;
}

/** Where the window is on the screens, and the size of the picture of it. */
export interface WindowPlace {
  bounds: Bounds;
  imageSize: WindowTree["imageSize"];
}

/** An element as the script gives it. `frame` is how macOS writes the place, in points of the screens. */
interface RawElement {
  role: string;
  title: string;
  value: string;
  description: string;
  frame: string;
  children: RawElement[];
}

// The script reads and never asks: macOS shows its question only from the settings row.
// A password field is skipped with everything in it.
const textScript = (pid: number, title: string) => `
ObjC.import("Foundation");
ObjC.bindFunction("AXUIElementCreateApplication", ["id", ["int"]]);
ObjC.bindFunction("AXUIElementCopyAttributeValue", ["int", ["id", "id", "id*"]]);
ObjC.bindFunction("CFCopyDescription", ["id", ["id"]]);
ObjC.bindFunction("AXUIElementSetMessagingTimeout", ["int", ["id", "float"]]);
function run() {
  const until = Date.now() + ${READ_MS};
  const read = (element, name) => {
    const out = Ref();
    return $.AXUIElementCopyAttributeValue(element, $(name), out) === 0 ? out[0] : null;
  };
  const string = (element, name) => {
    const value = read(element, name);
    if (!value || value.isNil() || !value.isKindOfClass($.NSString)) return "";
    return String(value.js).replace(/[ \\t]+/g, " ").trim();
  };
  const list = (element, name) => {
    const value = read(element, name);
    if (!value || value.isNil() || !value.isKindOfClass($.NSArray)) return [];
    const items = [];
    for (let i = 0; i < value.count; i++) items.push(value.objectAtIndex(i));
    return items;
  };
  const app = $.AXUIElementCreateApplication(${pid});
  $.AXUIElementSetMessagingTimeout(app, 1);
  const title = ${JSON.stringify(title)};
  const windows = list(app, "AXWindows");
  const window = windows.find((one) => string(one, "AXTitle") === title) || read(app, "AXFocusedWindow") || windows[0];
  if (!window) return JSON.stringify({ root: null, truncated: false });
  let root = null;
  let length = 0;
  let seen = 0;
  let truncated = false;
  const stack = [{ element: window, siblings: null, depth: 1 }];
  while (stack.length) {
    if (++seen > ${MAX_ELEMENTS} || Date.now() > until || length > ${MAX_CHARS}) {
      truncated = true;
      break;
    }
    const { element, siblings, depth } = stack.pop();
    if (string(element, "AXSubrole") === "AXSecureTextField") continue;
    const frame = read(element, "AXFrame");
    const node = {
      role: string(element, "AXRole"),
      title: string(element, "AXTitle"),
      value: string(element, "AXValue"),
      description: string(element, "AXDescription"),
      frame: frame && !frame.isNil() ? String($.CFCopyDescription(frame).js) : "",
      children: [],
    };
    length += node.title.length + node.value.length + node.description.length;
    if (siblings) siblings.push(node);
    else root = node;
    const children = list(element, "AXChildren");
    if (depth < ${MAX_DEPTH}) stack.push(...children.reverse().map((child) => ({ element: child, siblings: node.children, depth: depth + 1 })));
    else if (children.length) truncated = true;
  }
  return JSON.stringify({ root, truncated });
}`;

/** The first part of a text, without half of an emoji at its end. */
const cut = (text: string, max: number) => (text.length > max ? text.slice(0, max).replace(/[\uD800-\uDBFF]$/, "") : text).trim();

/** The lines of a window from top to bottom, without a line that repeats the one before it. */
function linesOf(root: RawElement): string[] {
  const lines: string[] = [];
  const visit = ({ title, value, description, children }: RawElement) => {
    for (const line of new Set([title, value, description])) if (line && line !== lines.at(-1)) lines.push(line);
    children.forEach(visit);
  };
  visit(root);
  return lines;
}

/** The place of an element in the picture; null when it is not in it. */
function boundsOf(frame: string, { bounds, imageSize }: WindowPlace): Bounds | null {
  const [x, y, w, h] = (/x:(\S+) y:(\S+) w:(\S+) h:(\S+)/.exec(frame)?.slice(1).map(Number) ?? [0, 0, 0, 0]) as [number, number, number, number];
  // Chromium gives an element that is scrolled away a frame of 1 point on the edge.
  if (!(w > 1 && h > 1)) return null;
  const across = imageSize.width / bounds.width;
  const down = imageSize.height / bounds.height;
  const left = Math.max(0, Math.round((x - bounds.x) * across));
  const top = Math.max(0, Math.round((y - bounds.y) * down));
  const right = Math.min(imageSize.width, Math.round((x + w - bounds.x) * across));
  const bottom = Math.min(imageSize.height, Math.round((y + h - bounds.y) * down));
  return right > left && bottom > top ? { x: left, y: top, width: right - left, height: bottom - top } : null;
}

/** The elements as T3 Code takes them, without groups that say nothing, and cut to what a message takes. */
function treeOf(root: RawElement, partial: boolean, place: WindowPlace): WindowTree {
  const elements = (raw: RawElement, isRoot = false): WindowElement[] => {
    const children = raw.children.flatMap((child) => elements(child));
    // "AXStaticText" is "static_text" in T3 Code.
    const role = raw.role.replace(/^AX/, "").replace(/(?<=[a-z])(?=[A-Z])/g, "_").toLowerCase().slice(0, 100) || "unknown";
    const name = cut(raw.title, 1_000);
    const value = cut(raw.value, 8_000);
    const description = cut(raw.description, 2_000);
    if (!isRoot && role === "group" && !name && !value && !description && children.length < 2) return children;
    const bounds = isRoot ? { x: 0, y: 0, ...place.imageSize } : boundsOf(raw.frame, place);
    return [{
      role,
      ...(name && { name }),
      ...(value && value !== name && { value }),
      ...(description && description !== name && description !== value && { description }),
      ...(bounds && { bounds }),
      children,
    }];
  };
  // T3 counts its own form, which names an unknown place. The first count is for the parts around the elements.
  let length = 256;
  let truncated = partial;
  const fit = (element: WindowElement): WindowElement | null => {
    const kept: WindowElement = { ...element, children: [] };
    const more = JSON.stringify({ bounds: null, ...kept }).length + 1;
    if (length + more > MAX_TREE_CHARS) {
      truncated = true;
      return null;
    }
    length += more;
    for (const child of element.children) {
      const next = fit(child);
      if (!next) break;
      kept.children.push(next);
    }
    return kept;
  };
  const kept = fit(elements(root, true)[0]!)!;
  return { imageSize: place.imageSize, truncated, root: kept };
}

/** The answer of the script, cut to what a message takes; null when the window gave no text. */
export function parseWindowText(raw: string, place?: WindowPlace): WindowText | null {
  const { root, truncated } = JSON.parse(raw) as { root: RawElement | null; truncated: boolean };
  const text = root ? linesOf(root).join("\n").trim() : "";
  if (!root || !text) return null;
  return {
    text: cut(text, MAX_CHARS),
    truncated: truncated || text.length > MAX_CHARS,
    ...(place && { tree: treeOf(root, truncated, place) }),
  };
}

/** What a window of a process says; with its place also the elements. Null without text; rejects when macOS or the app does not answer in time. */
export async function readWindowText(pid: number, title: string, place?: WindowPlace): Promise<WindowText | null> {
  return parseWindowText(await runScript(textScript(pid, title), LIMIT_MS), place);
}
