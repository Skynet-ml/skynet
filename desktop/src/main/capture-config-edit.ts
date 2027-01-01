/** Add or remove the capture binding in the text of a niri or Hyprland config, as T3 Code does (MIT, captureConfigEdit.ts). The rest of the text stays as the user wrote it. */
import { CaptureConfigError } from "./capture-config-error";
import { type KdlNode, readKdlNodes } from "./capture-config-kdl";

export type CaptureConfigFormat = "niri" | "hyprland" | "hyprland-lua";
export type CaptureConfigOperation = "install" | "remove";

/** The keys before the user chooses others. */
const DEFAULT_KEYS = "Ctrl+Shift+2";
/** The name of the capture in the shortcut portal of Hyprland. */
export const HYPRLAND_ACTION = "capture-window";
/** Where a niri binding calls this app. */
export const NIRI_PATH = "/com/skynet/SnapShot";
export const NIRI_INTERFACE = "com.skynet.SnapShot";

const MODIFIERS: Record<string, "Ctrl" | "Alt" | "Shift" | "Super"> = {
  ctrl: "Ctrl", control: "Ctrl", alt: "Alt", option: "Alt", shift: "Shift", super: "Super", meta: "Super", cmd: "Super",
};
/** The modifiers in the order of a label, with their bits in Hyprland. */
const ORDER = [["Ctrl", 4], ["Alt", 8], ["Shift", 1], ["Super", 64]] as const;

/** The keys of a binding such as "Ctrl+Shift+2". */
export function captureConfigKeys(input = DEFAULT_KEYS) {
  const names = input.toLowerCase().split("+").map((name) => name.trim());
  const [key = "", ...more] = names.filter((name) => !Object.hasOwn(MODIFIERS, name));
  const modifiers = ORDER.filter(([modifier]) => names.some((name) => MODIFIERS[name] === modifier));
  if (more.length || !/^(?:[a-z0-9]|f(?:[1-9]|1[0-9]|2[0-4]))$/.test(key) || !modifiers.some(([name]) => name !== "Shift")) throw new CaptureConfigError("keys");
  return {
    label: [...modifiers.map(([name]) => name), key.toUpperCase()].join("+"),
    modifiers: modifiers.map(([name]) => name.toUpperCase()).join(" "),
    key: key.toUpperCase(),
    mask: modifiers.reduce((mask, [, bit]) => mask | bit, 0),
  };
}

function sameKeys(left: string, right: string) {
  try {
    return captureConfigKeys(left).label === captureConfigKeys(right).label;
  } catch {
    return false;
  }
}

/** The keys as a label; keys that this app does not accept stay as the user wrote them. */
function keysLabel(keys = DEFAULT_KEYS) {
  try {
    return captureConfigKeys(keys).label;
  } catch {
    return keys;
  }
}

export function captureConfigBinding(format: CaptureConfigFormat, appId: string, keys = DEFAULT_KEYS) {
  if (!/^[A-Za-z0-9_.-]+$/.test(appId)) throw new Error("the id of this app cannot be in a config");
  const chord = captureConfigKeys(keys);
  if (format === "niri")
    return `${chord.label} repeat=false { spawn "gdbus" "call" "--session" "--dest" "${appId}.SnapShot" "--object-path" "${NIRI_PATH}" "--method" "${NIRI_INTERFACE}.Capture"; }`;
  const action = `${appId}:${HYPRLAND_ACTION}`;
  return format === "hyprland-lua"
    ? `hl.bind("${chord.label.toUpperCase().replaceAll("+", " + ")}", hl.dsp.global("${action}"))`
    : `bind = ${chord.modifiers}, ${chord.key}, global, ${action}`;
}

function niriBinds(source: string) {
  const blocks = readKdlNodes(source).filter((node) => node.name === "binds");
  if (blocks.length > 1 || blocks.some((node) => node.close === undefined)) throw new CaptureConfigError("binds");
  return blocks[0];
}

function niriCaptureNode(node: KdlNode, appId: string) {
  const expected = readKdlNodes(captureConfigBinding("niri", appId))[0]!.children[0]!;
  const action = node.children[0];
  return (
    node.children.length === 1 &&
    action?.children.length === 0 &&
    JSON.stringify(action.header.map((token) => token.value)) === JSON.stringify(expected.header.map((token) => token.value))
  );
}

const HYPRLAND_MODIFIER_ALIASES = new Map([
  ["mod1", "alt"],
  ["mod4", "meta"],
  ["win", "meta"],
  ["logo", "meta"],
]);

// Hyprland also accepts `_` between modifiers, but key names such as Super_L contain it.
function normalizeHyprlandKeys(mods: string, key?: string) {
  const parts = key === undefined ? mods.trim().split(/[\s+]+/) : [mods, key];
  const keyToken = (parts.pop() ?? "").trim();
  const tokens = parts
    .join(" ")
    .split(/[\s+_]+/)
    .filter(Boolean)
    .map((token) => HYPRLAND_MODIFIER_ALIASES.get(token.toLowerCase()) ?? token);
  return [...tokens, keyToken].join("+");
}

function hyprlandBinds(source: string, lua: boolean) {
  const bindings: { start: number; end: number; keys: string; action: string }[] = [];
  let start = 0;
  for (const line of source.split(/(?<=\n)/)) {
    const legacy =
      !lua && /^\s*bind([a-z]*)\s*=\s*([^,]*),\s*([^,]*),\s*(.*?)\s*(?:#.*)?$/.exec(line.trimEnd());
    const modern = lua && /^\s*hl\.bind\(\s*(["'])(.*?)\1\s*,(.*)$/.exec(line.trimEnd());
    const global =
      modern &&
      /^\s*hl\.dsp\.global\(\s*(["'])(.*?)\1\s*\)\s*\)\s*;?\s*(?:--.*)?$/.exec(modern[3]!);
    if (legacy) {
      // The d flag inserts a description field before the dispatcher.
      const fields = legacy[4]!.split(",");
      const dispatcher = legacy[1]!.includes("d") ? 1 : 0;
      bindings.push({
        start,
        end: start + line.length,
        keys: normalizeHyprlandKeys(legacy[2]!, legacy[3]!),
        action:
          fields[dispatcher]?.trim() === "global"
            ? fields.slice(dispatcher + 1).join(",").trim()
            : "",
      });
    }
    if (modern)
      bindings.push({
        start,
        end: start + line.length,
        keys: normalizeHyprlandKeys(modern[2]!),
        action: global ? global[2]! : "",
      });
    start += line.length;
  }
  return bindings;
}

/** A binding after an open submap works only inside that submap. */
function hyprlandSubmapOpen(source: string) {
  const last = [...source.matchAll(/^[ \t]*submap[ \t]*=[ \t]*([^#\r\n]*)/gm)].at(-1);
  return last !== undefined && last[1]!.trim() !== "reset";
}

export function niriConfigIncludes(source: string) {
  return readKdlNodes(source)
    .filter((node) => node.name === "include")
    .map((node) => {
      const path = node.header.find(
        (token, index) => index > 0 && token.quoted && node.header[index - 1]?.value !== "=",
      )?.value;
      if (!path) throw new CaptureConfigError("include");
      const optional = node.header.some(
        (token, index) =>
          token.value === "optional" &&
          node.header[index + 1]?.value === "=" &&
          node.header[index + 2]?.value === "true",
      );
      return { path, optional };
    });
}

export function niriConfigConflict(source: string, appId: string, keys: string) {
  return (
    niriBinds(source)?.children.some(
      (node) => sameKeys(node.name, keys) && !niriCaptureNode(node, appId),
    ) ?? false
  );
}

function removeNodes(source: string, ranges: { start: number; end: number; kept?: string }[]) {
  let result = source;
  for (const range of [...ranges].sort((a, b) => b.start - a.start)) {
    const lineStart = source.lastIndexOf("\n", range.start - 1) + 1;
    const nextLine = source.indexOf("\n", range.end);
    const lineEnd = nextLine < 0 ? source.length : nextLine;
    const wholeLine =
      !range.kept &&
      !source.slice(lineStart, range.start).trim() &&
      !source.slice(range.end, lineEnd).trim();
    result =
      result.slice(0, wholeLine ? lineStart : range.start) +
      (range.kept ?? "") +
      result.slice(wholeLine ? Math.min(lineEnd + 1, source.length) : range.end);
  }
  return result;
}

// A top-level return must end the chunk, so appending a binding after it would break the config.
// Block depth, not indentation, decides scope. Long brackets are rejected before this runs.
function luaTopLevelReturn(source: string) {
  const code = source.replace(/--[^\n]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'/g, " ");
  let depth = 0;
  for (const [word] of code.matchAll(/\b(?:function|if|do|repeat|end|until|return)\b/g)) {
    if (word === "return" && depth === 0) return true;
    if (word === "end" || word === "until") depth--;
    else if (word !== "return") depth++;
  }
  return false;
}

export function editCaptureConfig(
  source: string,
  format: CaptureConfigFormat,
  appId: string,
  operation: CaptureConfigOperation,
  requestedKeys?: string,
) {
  if (format === "hyprland-lua" && (/\[=*\[/.test(source) || luaTopLevelReturn(source)))
    throw new CaptureConfigError("lua");
  const niri = format === "niri";
  const existing = niri
    ? (niriBinds(source)?.children ?? [])
        .filter((node) => niriCaptureNode(node, appId))
        .map((node) => ({ ...node, keys: node.name }))
    : hyprlandBinds(source, format === "hyprland-lua").filter(
        (bind) => bind.action === `${appId}:${HYPRLAND_ACTION}`,
      );
  if (operation === "remove") return { after: removeNodes(source, existing), shortcut: keysLabel(requestedKeys ?? existing[0]?.keys) };
  const keys = captureConfigKeys(requestedKeys ?? existing[0]?.keys).label;
  if (operation === "install" && existing.length === 1 && sameKeys(existing[0]!.keys, keys))
    return { after: source, shortcut: keys };
  let after = removeNodes(source, existing);
  const conflict = niri
    ? niriConfigConflict(after, appId, keys)
    : hyprlandBinds(after, format === "hyprland-lua").some((bind) => sameKeys(bind.keys, keys));
  if (conflict) throw new CaptureConfigError("taken", keys);
  const newline = source.includes("\r\n") ? "\r\n" : "\n";
  const binding = captureConfigBinding(format, appId, keys);
  if (niri) {
    const block = niriBinds(after);
    if (block?.close !== undefined) {
      const lineStart = after.lastIndexOf("\n", block.close - 1) + 1;
      const indent = after.slice(lineStart, block.close);
      if (!indent.trim())
        after =
          after.slice(0, lineStart) + indent + "    " + binding + newline + after.slice(lineStart);
      else
        after =
          after.slice(0, block.close) +
          newline +
          "    " +
          binding +
          newline +
          after.slice(block.close);
    } else
      after += `${after && !after.endsWith("\n") ? newline : ""}${newline}binds {${newline}    ${binding}${newline}}${newline}`;
    readKdlNodes(after);
  } else {
    if (format === "hyprland" && hyprlandSubmapOpen(after)) throw new CaptureConfigError("submap");
    // Do not append executable Lua inside a block/string, or after an early return.
    after += `${after && !after.endsWith("\n") ? newline : ""}${newline}${binding}${newline}`;
  }
  return { after, shortcut: keys };
}
