import { randomUUID } from "node:crypto";

import type { ImageContent, Input, TextContent, ToolResult } from "./agent-browser";

// Computer use: the chat agent operates native Mac apps through cua-driver.
// The flow follows Claude's computer use: the agent asks for a set of apps
// (request_access), the user allows or denies them in a card in the chat, and
// each allowed app gets a tier from its category. Browsers are read-only,
// terminals and IDEs take only left clicks and scrolls, and other apps take
// full control. Every action names one app. The driver's own cursor overlay
// shows where the agent moves and clicks, as Codex does.
// As in Claude, full-screen control (the whole display, the real pointer) and
// the clipboard each need their own card, and both end with the turn. Full-screen
// input needs this chat's access, at the tier, to the app in front, and pointer
// input also to the app whose window is under each point.
// This file has no Electron import, so tests drive it with a fake driver.

/** The file in the local state folder that tells the backend where the control server is. */
export const COMPUTER_CONTROL_FILE = "agent-computer.json";
/** The driver session that owns the agent cursor and the snapshots. */
export const DRIVER_SESSION = "skynet-agent";

/** How long an access card waits for the user before it counts as a deny. */
export const ACCESS_TIMEOUT_MS = 4 * 60_000;
/** How long the "using" bar stays after the agent's last action. */
export const USING_IDLE_MS = 90_000;
const MAX_REQUEST_APPS = 16;
const MAX_BATCH = 32;
const MAX_SUMMARY_ROWS = 250;
/** How many elements app_ax_find reads. The driver stops at 250 by default, so a search must ask for more. */
const MAX_FIND_ELEMENTS = 2000;
/** The long side of every screenshot the agent gets, so each image has a known cost. */
export const MAX_IMAGE_SIDE = 1280;
const MAX_CLIPBOARD_TEXT = 100_000;
/**
 * The most text in one driver call. The driver types about 16 ms for each
 * character and cannot stop in the middle, so this bounds what still arrives after Stop.
 */
const TYPE_CHUNK = 50;
const DESKTOP = { kind: "desktop", display_id: "primary" } as const;

/** What an app allows. */
export type Tier = "read" | "click" | "full";

/** One installed or running app, as the driver lists it. */
export interface AppInfo {
  name: string;
  bundleId: string;
  pid: number;
  running: boolean;
  path: string;
  /** True for the app in front. */
  active?: boolean;
}

/** One call's result from the driver, in MCP shape. */
export interface DriverResult {
  content: (TextContent | ImageContent)[];
  isError?: boolean;
  structuredContent?: Record<string, unknown>;
}

/** The cua-driver connection. The real one is in agent-computer-driver.ts. */
export interface DriverClient {
  call(tool: string, args: Record<string, unknown>): Promise<DriverResult>;
}

/** One app in an access card. */
export interface AccessApp {
  name: string;
  bundleId: string;
  tier: Tier;
  /** A data: URL of the app's icon, when the host can read it. */
  icon?: string;
}

/** What a card asks for: apps, full-screen control, or the clipboard. */
export type AccessKind = "apps" | "screen" | "clipboard";

/** An access card that waits for the user. */
export interface AccessRequest {
  id: string;
  chat: string;
  kind: AccessKind;
  reason: string;
  /** The apps of an "apps" card; empty for the other kinds. */
  apps: AccessApp[];
}

/**
 * What the web app shows: the open access cards, and what the agent uses now.
 * `screen` is true while a chat holds full-screen control; the bar then stays until it ends.
 */
export interface ComputerState {
  pending: AccessRequest[];
  using: { chat: string; name: string; bundleId: string; screen?: boolean } | null;
  /** True while any chat holds a grant, the clipboard or the screen, so the user can always press Stop. */
  access: boolean;
}

/** What an app's Info.plist says about its category. */
export interface AppTraits {
  /** The app opens http and https links. */
  browser: boolean;
  /** The app is a developer tool, or it opens shell scripts. */
  developer: boolean;
}

/** One running tool call: the chat that makes it, and the signal that ends it early. */
interface Call {
  chat: string;
  signal: AbortSignal;
}

interface Snapshot {
  windowId: number;
  snapshotId: string;
  elements: Map<number, { token: string; center: [number, number] | null }>;
}

interface Session {
  pid: number;
  windowId: number | null;
  snapshot: Snapshot | null;
  /** The window of the agent's last image is gone, so its coordinates mean nothing until the next app_screenshot. */
  closed: boolean;
}

interface Pending extends AccessRequest {
  resolve: (allow: boolean) => void;
}

const BROWSER_IDS = [
  "com.apple.safari",
  "com.apple.safaritechnologypreview",
  "com.google.chrome",
  "org.chromium.chromium",
  "org.mozilla.firefox",
  "org.mozilla.nightly",
  "com.microsoft.edgemac",
  "company.thebrowser.",
  "com.brave.browser",
  "com.operasoftware.opera",
  "com.vivaldi.vivaldi",
  "app.zen-browser.zen",
  "com.kagi.kagimacos",
  "com.duckduckgo.macos.browser",
  "org.torproject.torbrowser",
  "org.mozilla.tor",
  "net.librewolf.librewolf",
  "io.gitlab.librewolf-community.librewolf",
  "com.openai.atlas",
  "ai.perplexity.comet",
  "net.waterfox.waterfox",
  "org.waterfoxproject.waterfox",
  "net.mullvad.mullvadbrowser",
  "com.electron.min",
  "io.ungoogled-software.ungoogled-chromium",
  "com.sigmaos.sigmaos.macos",
  "ru.yandex.desktop.yandex-browser",
];
const CLICK_IDS = [
  "com.apple.terminal",
  "com.googlecode.iterm2",
  "dev.warp.",
  "net.kovidgoyal.kitty",
  "com.github.wez.wezterm",
  "org.alacritty",
  "io.alacritty",
  "com.mitchellh.ghostty",
  "co.zeit.hyper",
  "com.microsoft.vscode",
  "com.vscodium",
  "com.todesktop.230313mzl4w4u92",
  "com.exafunction.windsurf",
  "com.jetbrains.",
  "com.google.android.studio",
  "com.apple.dt.xcode",
  "com.sublimetext.",
  "dev.zed.zed",
  "com.panic.nova",
  "org.tabby",
  "com.raphaelamorim.rio",
  "com.cmuxterm.app",
  "com.conductor.app",
  "org.electerm.electerm",
  "com.termius-dmg.mac",
  "com.lemonmojo.royaltsx.app",
  "com.google.antigravity",
  "dev.kiro.desktop",
  "com.trae.app",
  "com.voideditor.void",
  "co.posit.positron",
  "com.rstudio.",
  "com.barebones.bbedit",
  "com.macromates.textmate",
  "cc.arduino.ide2",
  "org.processing.",
  "epp.package.",
  "org.python.idle",
  "org.python.pythonlauncher",
  // Script tools run what is typed into them, so they are the same risk as a terminal.
  "com.apple.scripteditor2",
  "com.apple.automator",
  "com.apple.shortcuts",
  "com.apple.folderactionssetup",
  "org.hammerspoon.hammerspoon",
  "com.stairways.keyboardmaestro",
  "com.hegenberg.bettertouchtool",
  "com.runningwithcrayons.alfred",
  "com.raycast.macos",
];
const BROWSER_NAMES = /^(safari|google chrome|chromium|firefox|microsoft edge|arc|brave browser|opera|vivaldi|zen|orion|dia|duckduckgo)\b/i;
const CLICK_NAMES = /^(terminal|iterm2?|warp|kitty|wezterm|alacritty|ghostty|hyper|visual studio code|code|vscodium|cursor|windsurf|xcode|android studio|sublime text|zed|nova|intellij idea|pycharm|webstorm|goland|clion|rider|rubymine|phpstorm|datagrip|rustrover|fleet)\b/i;

/**
 * Give an app its tier from its category, as Claude does.
 *
 * Args:
 *   app: The app's name and bundle id.
 *   traits: What its Info.plist says. It catches an app that the lists do not name.
 *     Null when the read failed: the app can be a terminal, so it allows only clicks.
 *
 * Returns:
 *   "read" for a browser, "click" for a terminal, IDE, script tool or unreadable app, and "full" for any other app.
 */
export function tierOf(app: { name: string; bundleId: string }, traits?: AppTraits | null): Tier {
  const id = app.bundleId.toLowerCase();
  if (traits?.browser || BROWSER_IDS.some((prefix) => id.startsWith(prefix)) || BROWSER_NAMES.test(app.name)) return "read";
  if (traits === null || traits?.developer || CLICK_IDS.some((prefix) => id.startsWith(prefix)) || CLICK_NAMES.test(app.name)) return "click";
  return "full";
}

const TIER_TEXT: Record<Tier, string> = {
  read: "read (screenshots only: no clicks, typing or keys)",
  click: "click (left click and scroll only: no typing, keys, right click, drag or menus)",
  full: "full",
};

const text = (value: string): TextContent => ({ type: "text", text: value });
const ok = (...content: (TextContent | ImageContent)[]): ToolResult => ({ content });
const fail = (message: string): ToolResult => ({ content: [text(message)], isError: true });

/** A tool error that goes back to the agent as its result. */
class ToolError extends Error {}

function str(input: Input, key: string): string | undefined {
  const value = input[key];
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function num(input: Input, key: string): number | undefined {
  const value = input[key];
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function point(input: Input, key: string): [number, number] | undefined {
  const value = input[key];
  if (value === undefined) return undefined;
  if (!Array.isArray(value) || value.length !== 2 || !value.every((n) => typeof n === "number" && Number.isFinite(n))) {
    throw new ToolError(`${key} must be two numbers: [x, y].`);
  }
  return [value[0] as number, value[1] as number];
}

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

/**
 * Read the driver's list_apps answer.
 *
 * Args:
 *   result: The driver result.
 *
 * Returns:
 *   The apps; an app with no name is left out.
 */
export function parseApps(result: DriverResult): AppInfo[] {
  const structured = record(result.structuredContent);
  let raw: unknown = structured?.apps;
  if (!Array.isArray(raw)) {
    for (const part of result.content) {
      if (part.type !== "text") continue;
      try {
        const parsed = JSON.parse(part.text) as unknown;
        raw = Array.isArray(parsed) ? parsed : record(parsed)?.apps;
      } catch {
        continue;
      }
      if (Array.isArray(raw)) break;
    }
  }
  const apps: AppInfo[] = [];
  for (const item of Array.isArray(raw) ? raw : []) {
    const app = record(item);
    if (!app || typeof app.name !== "string" || !app.name) continue;
    apps.push({
      name: app.name,
      bundleId: typeof app.bundle_id === "string" ? app.bundle_id : "",
      pid: typeof app.pid === "number" ? app.pid : 0,
      running: app.running === true,
      path: typeof app.launch_path === "string" ? app.launch_path : "",
      active: app.active === true,
    });
  }
  return apps;
}

interface WindowInfo {
  windowId: number;
  pid: number;
  title: string;
  z: number | null;
  onScreen: boolean;
  layer: number | null;
  bounds: Bounds | null;
}

interface Bounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

function parseBounds(value: unknown): Bounds | null {
  const box = record(value);
  if (!box) return null;
  const { x, y, width, height } = box;
  if (![x, y, width, height].every((n) => typeof n === "number" && Number.isFinite(n))) return null;
  return { x, y, width, height } as Bounds;
}

/** Whether a window covers a point. A window with unknown bounds counts as covering it. */
function covers({ bounds }: WindowInfo, [x, y]: [number, number]): boolean {
  return !bounds || (x >= bounds.x && x < bounds.x + bounds.width && y >= bounds.y && y < bounds.y + bounds.height);
}

/**
 * Read the windows in a driver answer (list_windows or launch_app).
 *
 * Args:
 *   result: The driver result.
 *
 * Returns:
 *   Each window's id, pid, title, z order (highest in front), layer, bounds in
 *   screen points and whether it is on the screen.
 */
export function parseWindows(result: DriverResult): WindowInfo[] {
  const raw = record(result.structuredContent)?.windows;
  const windows: WindowInfo[] = [];
  for (const item of Array.isArray(raw) ? raw : []) {
    const win = record(item);
    if (!win || typeof win.window_id !== "number") continue;
    windows.push({
      windowId: win.window_id,
      pid: typeof win.pid === "number" ? win.pid : 0,
      title: typeof win.title === "string" ? win.title : "",
      z: typeof win.z_index === "number" ? win.z_index : null,
      onScreen: win.is_on_screen !== false,
      layer: typeof win.layer === "number" ? win.layer : null,
      bounds: parseBounds(win.bounds),
    });
  }
  return windows;
}

function frameCenter(frame: unknown): [number, number] | null {
  const box = record(frame);
  if (!box) return null;
  const [x, y, w, h] = [box.x, box.y, box.width ?? box.w, box.height ?? box.h];
  if (![x, y, w, h].every((n) => typeof n === "number" && Number.isFinite(n))) return null;
  return [Math.round((x as number) + (w as number) / 2), Math.round((y as number) + (h as number) / 2)];
}

/**
 * Turn a get_window_state answer into a snapshot and Claude's compact summary:
 * one `[N] role "label" (x,y)` line for each element.
 *
 * Args:
 *   result: The driver result, read with tree_format "elements".
 *   windowId: The window that was read.
 *   role: Keep only the lines of this role, with or without its "AX" prefix.
 *
 * Returns:
 *   The snapshot, the summary lines, and whether the driver stopped before the
 *   end of the window; null when the answer has no elements.
 */
export function parseSnapshot(result: DriverResult, windowId: number, role = ""): { snapshot: Snapshot; lines: string[]; truncated: boolean } | null {
  const structured = record(result.structuredContent);
  const raw = structured?.elements;
  if (!structured || typeof structured.snapshot_id !== "string" || !Array.isArray(raw)) return null;
  const snapshot: Snapshot = { windowId, snapshotId: structured.snapshot_id, elements: new Map() };
  const lines: string[] = [];
  const wanted = role.toLowerCase();
  let matches = 0;
  for (const item of raw) {
    const el = record(item);
    if (!el || typeof el.element_index !== "number") continue;
    const index = el.element_index;
    const token = typeof el.element_token === "string" ? el.element_token : `${snapshot.snapshotId}:${index}`;
    const center = frameCenter(el.frame);
    snapshot.elements.set(index, { token, center });
    const elementRole = typeof el.role === "string" ? el.role : "element";
    if (![wanted, `ax${wanted}`].some((prefix) => elementRole.toLowerCase().startsWith(prefix))) continue;
    matches++;
    if (lines.length >= MAX_SUMMARY_ROWS) continue;
    const label = [el.label, el.value].filter((v) => typeof v === "string" && v.trim()).map((v) => String(v).trim().slice(0, 80));
    const depth = typeof el.depth === "number" ? Math.min(el.depth, 12) : 0;
    lines.push(`${"  ".repeat(depth)}[${index}] ${elementRole}${label.length ? ` "${label.join(" = ")}"` : ""}${center ? ` (${center[0]},${center[1]})` : ""}`);
  }
  if (matches > lines.length) lines.push(`… ${matches - lines.length} more elements. Use app_ax_find with title_contains or role to search.`);
  return { snapshot, lines, truncated: structured.truncated === true };
}

const MODIFIERS = new Set(["cmd", "shift", "option", "ctrl", "fn"]);
const KEY_ALIASES: Record<string, string> = { command: "cmd", meta: "cmd", super: "cmd", control: "ctrl", alt: "option", opt: "option", enter: "return", esc: "escape" };

/**
 * Split a key combo such as "cmd+shift+t" into modifiers and one key.
 *
 * Args:
 *   combo: The combo.
 *
 * Returns:
 *   The modifiers and the key.
 */
export function parseCombo(combo: string): { modifiers: string[]; key: string } {
  const parts = combo
    .split("+")
    .map((p) => p.trim().toLowerCase())
    .filter(Boolean)
    .map((p) => KEY_ALIASES[p] ?? p);
  const key = parts.pop();
  if (!key) throw new ToolError("combo is empty. Send a key such as 'return' or 'cmd+s'.");
  const bad = parts.find((p) => !MODIFIERS.has(p));
  if (bad) throw new ToolError(`${bad} is not a modifier. Use cmd, shift, option, ctrl or fn.`);
  return { modifiers: parts, key };
}

const ARROWS = ["up", "down", "left", "right"];
/** The keys full-screen input can press. F-keys, media keys and the globe key belong to macOS, so they are not here. */
const SCREEN_KEY = /^([a-z0-9\-=[\]\\;',./`]|return|tab|space|escape|delete|backspace|forward_delete|up|down|left|right|home|end|pageup|pagedown)$/;
const CLICK_MODIFIERS = ["cmd", "shift", "option", "ctrl"];

/**
 * Tell whether macOS, and not the app in front, can take a key press. Such a key
 * leaves the allowed app: it opens Spotlight, switches the app or the space, or
 * locks the Mac. Keys that are not known count as system keys.
 *
 * Args:
 *   combo: The parsed combo, so aliases, case and order do not matter.
 *
 * Returns:
 *   True when full-screen input must not send it.
 */
export function isSystemCombo({ modifiers, key }: { modifiers: string[]; key: string }): boolean {
  const [cmd, shift, option, ctrl, fn] = ["cmd", "shift", "option", "ctrl", "fn"].map((m) => modifiers.includes(m));
  if (fn || !SCREEN_KEY.test(key)) return true;
  // VoiceOver and most window managers and launchers listen on ctrl+option.
  if (ctrl && option) return true;
  // Spotlight, Finder search, the input source, the character viewer and launchers.
  if (key === "space") return cmd || option || ctrl;
  // The app switcher.
  if (key === "tab") return cmd || option;
  // Force quit and the game overlay.
  if (key === "escape") return cmd;
  // Mission Control and Spaces. With cmd these keys belong to the app.
  if (ctrl && !cmd && (ARROWS.includes(key) || /^[0-9]$/.test(key))) return true;
  // Screenshots, lock, log out, the Dock, screen zoom, and the services that send the selected
  // text to another app. The driver presses the US place of a letter, so on a French layout "a"
  // is Q: a list of refused letters cannot be complete, and only these common app shortcuts pass.
  if (cmd && (ctrl || shift || option) && key.length === 1) return option || !(ctrl ? !shift && key === "f" : "gnsv".includes(key));
  return false;
}

/**
 * Split text into short pieces for the driver, between characters as the user sees them.
 *
 * Args:
 *   value: The text.
 *
 * Returns:
 *   The pieces, in order.
 */
function textChunks(value: string): string[] {
  const chunks: string[] = [];
  let chunk = "";
  for (const { segment } of new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(value)) {
    // A character can have any number of marks. One that is too long splits between code points.
    for (const part of segment.length > TYPE_CHUNK ? segment : [segment]) {
      if (chunk.length + part.length > TYPE_CHUNK) {
        chunks.push(chunk);
        chunk = "";
      }
      chunk += part;
    }
  }
  chunks.push(chunk);
  return chunks;
}

/** Whether a listed app is the app of a grant. Only an exact match counts: a similar name can be any other app. */
function sameApp(granted: AccessApp, app: AppInfo): boolean {
  return granted.bundleId ? app.bundleId === granted.bundleId : !app.bundleId && app.name === granted.name;
}

/** The host side: what it knows about the apps on this Mac, and which app is this one. */
export interface ComputerHost {
  /** What the app's Info.plist says, from its .app path; null when it cannot be read. */
  traits?: (appPath: string) => Promise<AppTraits | null>;
  /** The app's icon as a data: URL, from its .app path. */
  icon?: (appPath: string) => Promise<string | undefined>;
  /** The bundle ids of this app (release, staging, dev): the agent never gets them. */
  ownBundleIds?: string[];
  /** This app's .app path and main pid, which catch a dev build whatever its bundle id. */
  ownPath?: string;
  ownPid?: number;
}

/**
 * Find the .app bundle that holds an executable.
 *
 * Args:
 *   execPath: The executable, as process.execPath.
 *
 * Returns:
 *   The bundle path, or undefined outside a bundle.
 */
export function appBundlePath(execPath: string): string | undefined {
  const at = execPath.lastIndexOf(".app/Contents/");
  return at === -1 ? undefined : execPath.slice(0, at + 4);
}

/**
 * Tell whether an app is this app, so the agent can never click its own approval cards.
 *
 * Args:
 *   app: An app from the driver.
 *   host: Who this app is.
 *
 * Returns:
 *   True for this app.
 */
export function isOwnApp(app: AppInfo, host: ComputerHost): boolean {
  // Each dev copy adds its own suffix to the dev id (scripts/bundle-resources.mjs).
  if (host.ownBundleIds?.some((id) => app.bundleId === id || app.bundleId?.startsWith(`${id}.`))) return true;
  if (host.ownPid && app.pid === host.ownPid) return true;
  const own = host.ownPath?.replace(/\/+$/, "");
  return Boolean(own && app.path && app.path.replace(/\/+$/, "") === own);
}

/**
 * The computer-use tools. Each tool takes the agent's input and returns a
 * ToolResult; it never throws.
 */
export class AgentComputer {
  private readonly grants = new Map<string, Map<string, AccessApp>>();
  private readonly pending = new Map<string, Pending>();
  /** The window each chat works in, by chat and app: one chat never acts on another chat's screenshot. */
  private readonly sessions = new Map<string, Map<string, Session>>();
  /** The running tool calls, so Stop and the end of a chat can end them. */
  private readonly live = new Map<AbortController, string>();
  /** The chats with an access request in progress; each chat has at most one card. */
  private readonly asking = new Set<string>();
  /** The chat that holds full-screen control; one chat at a time. */
  private screenChat: string | null = null;
  /** Screen points for each pixel of the latest full-screen screenshot; null before the first one. */
  private screenScale: [number, number] | null = null;
  /** The chats the user allowed to read and write the clipboard, until their turn ends. */
  private readonly clipboard = new Set<string>();
  private using: ComputerState["using"] = null;
  private idle: ReturnType<typeof setTimeout> | null = null;
  private readonly listeners = new Set<() => void>();
  /** Whether the driver session's cursor has its click ripple set; end_session drops the cursor and the setting. */
  private cursorStyled = false;

  constructor(
    private readonly driver: DriverClient,
    private readonly host: ComputerHost = {},
  ) {}

  /** The state the web app shows. */
  state(): ComputerState {
    return {
      pending: [...this.pending.values()].map(({ id, chat, kind, reason, apps }) => ({ id, chat, kind, reason, apps })),
      using: this.screenChat !== null ? { chat: this.screenChat, name: "", bundleId: "", screen: true } : this.using,
      access: this.grants.size > 0 || this.clipboard.size > 0 || this.screenChat !== null,
    };
  }

  /** Call the listener after each change of the state. */
  onChange(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private changed(): void {
    for (const listener of this.listeners) listener();
  }

  /**
   * Answer an access card.
   *
   * Args:
   *   id: The card's id.
   *   allow: True for Allow, false for Deny.
   *
   * Returns:
   *   False when no card has this id.
   */
  respond(id: string, allow: boolean): boolean {
    const request = this.pending.get(id);
    if (!request) return false;
    request.resolve(allow);
    return true;
  }

  /**
   * The user's Stop: end every running call, deny every open card, take back
   * every grant, and end the driver session, so the cursor goes away. The agent
   * must ask again.
   *
   * Args:
   *   reason: What the agent reads as the result of a call that this ends.
   */
  async stop(reason = "The user pressed Stop. Do not continue with the computer unless the user asks you to."): Promise<void> {
    this.abortCalls(reason);
    this.grants.clear();
    this.clipboard.clear();
    this.setScreen(null);
    await this.release();
  }

  /**
   * End what lasts one turn: full-screen control, the clipboard and any call that still runs.
   *
   * Args:
   *   chat: The chat whose turn ended.
   */
  turnEnded(chat: string): void {
    this.abortCalls("The turn ended.", chat);
    this.clipboard.delete(chat);
    if (this.screenChat === chat) this.setScreen(null);
    this.changed();
  }

  /**
   * End all access of a chat that the user closed or deleted.
   *
   * Args:
   *   chat: The chat.
   */
  async chatEnded(chat: string): Promise<void> {
    this.grants.delete(chat);
    this.turnEnded(chat);
    await this.release(chat);
  }

  private abortCalls(message: string, chat?: string): void {
    for (const [controller, owner] of [...this.live]) if (chat === undefined || owner === chat) controller.abort(new ToolError(message));
  }

  private setScreen(chat: string | null): void {
    this.screenChat = chat;
    this.screenScale = null;
  }

  /** Forget the windows and snapshots of one chat, or of all; the last one ends the driver session. */
  private async release(chat?: string): Promise<void> {
    const hadSessions = this.sessions.size > 0 || this.using !== null;
    if (chat === undefined) this.sessions.clear();
    else this.sessions.delete(chat);
    if (chat === undefined || this.using?.chat === chat) this.clearUsing();
    this.changed();
    if (!hadSessions || this.sessions.size > 0) return;
    this.cursorStyled = false;
    await this.driver.call("end_session", { session: DRIVER_SESSION }).catch(() => undefined);
  }

  private clearUsing(): void {
    if (this.idle) clearTimeout(this.idle);
    this.idle = null;
    this.using = null;
  }

  /**
   * Run one tool.
   *
   * Args:
   *   chat: The chat that calls it; grants belong to one chat.
   *   name: The tool's name.
   *   input: The tool's input.
   *   signal: Ends the call early, for example when the caller goes away. An
   *     ended call sends no more input, and its open card closes with no grant.
   *
   * Returns:
   *   The result. An error comes back as a result with isError.
   */
  async run(chat: string, name: string, input: Input, signal?: AbortSignal): Promise<ToolResult> {
    const controller = new AbortController();
    this.live.set(controller, chat);
    try {
      return await this.attempt(name, input, { chat, signal: signal ? AbortSignal.any([controller.signal, signal]) : controller.signal });
    } finally {
      this.live.delete(controller);
    }
  }

  private async attempt(name: string, input: Input, call: Call): Promise<ToolResult> {
    try {
      return await this.dispatch(name, input ?? {}, call);
    } catch (err) {
      return fail(err instanceof ToolError ? err.message : `${name} failed: ${(err as Error).message}`);
    }
  }

  private async dispatch(name: string, input: Input, call: Call): Promise<ToolResult> {
    switch (name) {
      case "request_access":
        return this.oneCard(call, () => this.requestAccess(input, call));
      case "list_apps":
        return this.listApps(input, call);
      case "list_granted_applications":
        return this.listGranted(call);
      case "open_application":
        return this.openApplication(input, call);
      case "app_screenshot":
        return this.screenshot(input, call);
      case "app_click":
        return this.click(input, call);
      case "app_type":
        return this.type(input, call);
      case "app_key":
        return this.key(input, call);
      case "app_scroll":
        return this.scroll(input, call);
      case "app_drag":
        return this.drag(input, call);
      case "app_zoom":
        return this.zoom(input, call);
      case "app_menu":
        return this.menu(input, call);
      case "app_ax_find":
        return this.axFind(input, call);
      case "app_list_windows":
        return this.listWindows(input, call);
      case "app_batch":
        return this.batch(input, call);
      case "app_release":
        return this.appRelease(input, call);
      case "request_full_control":
        return this.oneCard(call, () => this.requestFullControl(input, call));
      case "release_full_control":
        return this.releaseFullControl(call);
      case "screenshot":
        return this.screenScreenshot(call);
      case "left_click":
        return this.screenClick(input, call);
      case "type":
        return this.screenType(input, call);
      case "key":
        return this.screenKey(input, call);
      case "scroll":
        return this.screenScroll(input, call);
      case "left_click_drag":
        return this.screenDrag(input, call);
      case "read_clipboard":
        return this.readClipboard(input, call);
      case "write_clipboard":
        return this.writeClipboard(input, call);
      default:
        return fail(`Unknown tool: ${name}`);
    }
  }

  /** Call the driver for a tool call that still runs. Every input goes through here, so an ended call sends no more. */
  private async driverCall(call: Call, tool: string, args: Record<string, unknown>): Promise<DriverResult> {
    call.signal.throwIfAborted();
    const result = await this.driver.call(tool, args);
    call.signal.throwIfAborted();
    if (result.isError) {
      const message = result.content.filter((p): p is TextContent => p.type === "text").map((p) => p.text).join("\n");
      throw new ToolError(message || `${tool} failed.`);
    }
    return result;
  }

  private async apps(call: Call): Promise<AppInfo[]> {
    return parseApps(await this.driverCall(call, "list_apps", {}));
  }

  private findApp(apps: AppInfo[], wanted: string): AppInfo | undefined {
    const want = wanted.trim().replace(/\.app$/i, "").toLowerCase();
    return (
      apps.find((a) => a.bundleId.toLowerCase() === want) ??
      apps.find((a) => a.name.toLowerCase() === want) ??
      (() => {
        const partial = apps.filter((a) => a.name.toLowerCase().includes(want));
        return partial.length === 1 ? partial[0] : undefined;
      })()
    );
  }

  /**
   * Hold the chat's one card while an access request runs. The request holds it
   * before its first wait, so two requests sent together cannot both open a card.
   */
  private async oneCard<T>(call: Call, work: () => Promise<T>): Promise<T> {
    if (this.asking.has(call.chat)) throw new ToolError("An access request already waits for the user. Wait for the answer.");
    this.asking.add(call.chat);
    try {
      return await work();
    } finally {
      this.asking.delete(call.chat);
    }
  }

  private async requestAccess(input: Input, call: Call): Promise<ToolResult> {
    const raw = input.apps;
    if (!Array.isArray(raw) || raw.length === 0 || !raw.every((a) => typeof a === "string" && a.trim())) {
      throw new ToolError("apps must be a list of app names or bundle ids.");
    }
    if (raw.length > MAX_REQUEST_APPS) throw new ToolError(`Ask for at most ${MAX_REQUEST_APPS} apps at a time.`);
    const reason = str(input, "reason") ?? "";
    const installed = await this.apps(call);
    const granted = this.grants.get(call.chat);
    const ask: AccessApp[] = [];
    const already: AccessApp[] = [];
    const missing: string[] = [];
    const refused: string[] = [];
    for (const wanted of raw as string[]) {
      const app = this.findApp(installed, wanted);
      if (!app) {
        missing.push(wanted);
        continue;
      }
      const id = app.bundleId || app.name;
      if (isOwnApp(app, this.host)) {
        refused.push(app.name);
        continue;
      }
      const have = granted?.get(id);
      if (have) already.push(have);
      else if (!ask.some((a) => (a.bundleId || a.name) === id)) {
        ask.push({ name: app.name, bundleId: app.bundleId, tier: await this.tier(app), icon: app.path && this.host.icon ? await this.host.icon(app.path).catch(() => undefined) : undefined });
      }
    }
    const lines: string[] = [];
    if (ask.length > 0) {
      const allow = await this.ask(call, "apps", reason, ask);
      if (allow) {
        const now = this.grants.get(call.chat) ?? new Map<string, AccessApp>();
        for (const app of ask) now.set(app.bundleId || app.name, app);
        this.grants.set(call.chat, now);
        this.changed();
        lines.push("The user allowed:", ...ask.map((a) => `- ${a.name} (${a.bundleId}): tier ${TIER_TEXT[a.tier]}`));
      } else {
        lines.push(`The user denied access to: ${ask.map((a) => a.name).join(", ")}. Do not ask again for these apps unless the user asks you to.`);
      }
    }
    if (already.length) lines.push("Already allowed:", ...already.map((a) => `- ${a.name} (${a.bundleId}): tier ${TIER_TEXT[a.tier]}`));
    if (missing.length) lines.push(`Not found on this Mac: ${missing.join(", ")}. Use list_apps to find the exact name.`);
    if (refused.length) lines.push(`Skynet cannot control itself: ${refused.join(", ")}.`);
    return ok(text(lines.join("\n")));
  }

  private async tier(app: AppInfo): Promise<Tier> {
    if (!this.host.traits) return tierOf(app);
    return tierOf(app, app.path ? await this.host.traits(app.path).catch(() => null) : null);
  }

  /**
   * Show one card in the chat and wait for the user's answer. No answer in time
   * counts as a deny. When the call ends early, the card closes and this throws.
   */
  private async ask(call: Call, kind: AccessKind, reason: string, apps: AccessApp[]): Promise<boolean> {
    call.signal.throwIfAborted();
    const id = randomUUID();
    const deny = () => this.pending.get(id)?.resolve(false);
    const timer = setTimeout(deny, ACCESS_TIMEOUT_MS);
    call.signal.addEventListener("abort", deny, { once: true });
    const allow = await new Promise<boolean>((resolve) => {
      this.pending.set(id, { id, chat: call.chat, kind, reason, apps, resolve });
      this.changed();
    });
    clearTimeout(timer);
    call.signal.removeEventListener("abort", deny);
    this.pending.delete(id);
    this.changed();
    call.signal.throwIfAborted();
    return allow;
  }

  private async listApps(input: Input, call: Call): Promise<ToolResult> {
    const query = str(input, "query")?.toLowerCase();
    const limit = Math.min(Math.max(Math.floor(num(input, "limit") ?? 50), 1), 500);
    let apps = await this.apps(call);
    if (query) apps = apps.filter((a) => a.name.toLowerCase().includes(query) || a.bundleId.toLowerCase().includes(query));
    apps = [...apps].sort((a, b) => Number(b.running) - Number(a.running));
    const shown = apps.slice(0, limit);
    const lines: string[] = [];
    // The tier can need reads from the disk, so a few apps at a time.
    for (let i = 0; i < shown.length; i += 20) {
      const row = async (a: AppInfo) => `${a.name} — ${a.bundleId || "no bundle id"} — ${a.running ? "running" : "installed"} — tier ${await this.tier(a)}`;
      lines.push(...(await Promise.all(shown.slice(i, i + 20).map(row))));
    }
    if (apps.length > shown.length) lines.push(`… ${apps.length - shown.length} more. Narrow the query.`);
    return ok(text(lines.join("\n") || "No app matches."));
  }

  private listGranted(call: Call): ToolResult {
    const granted = [...(this.grants.get(call.chat)?.values() ?? [])];
    if (granted.length === 0) return ok(text("No app is allowed in this chat. Call request_access first."));
    return ok(text(granted.map((a) => `${a.name} (${a.bundleId}): tier ${TIER_TEXT[a.tier]}`).join("\n")));
  }

  /** Find the grant for an app in this chat, and refuse an app the tier does not allow for this kind of action. */
  private grant(input: Input, call: Call, need: Tier): AccessApp {
    const wanted = str(input, "app");
    if (!wanted) throw new ToolError("app is required: the bundle id or name of an allowed app.");
    const want = wanted.replace(/\.app$/i, "").toLowerCase();
    const granted = [...(this.grants.get(call.chat)?.values() ?? [])];
    const app = granted.find((a) => a.bundleId.toLowerCase() === want) ?? granted.find((a) => a.name.toLowerCase() === want);
    return this.allow(app, wanted, need);
  }

  /** Find the grant for an app that the driver lists, with the same checks. */
  private grantOf(listed: AppInfo, call: Call, need: Tier): AccessApp {
    const app = [...(this.grants.get(call.chat)?.values() ?? [])].find((a) => sameApp(a, listed));
    return this.allow(app, listed.bundleId || listed.name, need);
  }

  private allow(app: AccessApp | undefined, wanted: string, need: Tier): AccessApp {
    if (!app) throw new ToolError(`${wanted} is not allowed in this chat. Call request_access with it first.`);
    const rank: Record<Tier, number> = { read: 0, click: 1, full: 2 };
    if (rank[app.tier] < rank[need]) {
      const why =
        app.tier === "read"
          ? `${app.name} is a browser, so it is view only: you can take screenshots but not click or type. Use the built-in browser tools for web pages.`
          : `${app.name} is a terminal, an IDE or a script tool, or Skynet could not read what it is, so it allows only left clicks and scrolls. Run shell commands with your own shell tools.`;
      throw new ToolError(why);
    }
    return app;
  }

  private markUsing(app: AccessApp, call: Call): void {
    const same = this.using?.chat === call.chat && this.using.bundleId === app.bundleId;
    this.clearUsing();
    this.using = { chat: call.chat, name: app.name, bundleId: app.bundleId };
    this.idle = setTimeout(() => {
      this.clearUsing();
      this.changed();
    }, USING_IDLE_MS);
    this.idle.unref?.();
    if (!same) this.changed();
  }

  private async pidOf(app: AccessApp, call: Call): Promise<number> {
    const found = (await this.apps(call)).find((a) => sameApp(app, a) && a.running && a.pid);
    if (!found) throw new ToolError(`${app.name} is not running. Call open_application first.`);
    return found.pid;
  }

  /**
   * Find the window a call goes to: the given one, the last one in a screenshot, or the front one.
   *
   * Args:
   *   app: The allowed app.
   *   input: The tool's input.
   *   call: The running call.
   *   read: True for a call that only reads. When the last window closed, it moves
   *     to the front window. Any other call fails, because its point is from the closed window.
   *
   * Returns:
   *   The app's session, with its window.
   */
  private async target(app: AccessApp, input: Input, call: Call, read = false): Promise<Session & { windowId: number }> {
    const key = app.bundleId || app.name;
    const pid = await this.pidOf(app, call);
    const sessions = this.sessions.get(call.chat) ?? new Map<string, Session>();
    this.sessions.set(call.chat, sessions);
    let session = sessions.get(key);
    if (!session || session.pid !== pid) {
      // A new pid means that the app restarted, so the old window is gone too.
      session = { pid, windowId: null, snapshot: null, closed: session !== undefined && (session.closed || session.windowId !== null) };
      sessions.set(key, session);
    }
    const asked = num(input, "window_id");
    if (asked === undefined && input.window_id !== undefined) throw new ToolError("window_id must be a number. Call app_list_windows to see the windows.");
    if (asked === undefined || asked !== session.windowId) {
      const windows = parseWindows(await this.driverCall(call, "list_windows", { pid, session: DRIVER_SESSION })).filter((w) => w.pid === pid);
      if (asked !== undefined) {
        // The driver takes any window id, so a grant for one app must not reach another app's window.
        if (!windows.some((w) => w.windowId === asked)) throw new ToolError(`Window ${asked} is not a window of ${app.name}. Call app_list_windows to see its windows.`);
        session.windowId = asked;
        session.snapshot = null;
      } else {
        if (session.windowId !== null && !windows.some((w) => w.windowId === session.windowId)) {
          session.windowId = null;
          session.snapshot = null;
          session.closed = true;
        }
        if (session.windowId === null) {
          const visible = windows.filter((w) => w.onScreen);
          const pool = visible.length ? visible : windows;
          const front = pool.reduce<WindowInfo | null>((best, w) => (!best || (w.z ?? -1) > (best.z ?? -1) ? w : best), null);
          if (!front) throw new ToolError(`${app.name} has no window. Call open_application to open one.`);
          session.windowId = front.windowId;
        }
        if (session.closed && !read) throw new ToolError(`The window of your last screenshot of ${app.name} closed or is not in use now, so nothing was sent. Call app_screenshot to see the current window.`);
      }
    }
    if (asked !== undefined) session.closed = false;
    return session as Session & { windowId: number };
  }

  private async openApplication(input: Input, call: Call): Promise<ToolResult> {
    const app = this.grant(input, call, "read");
    const result = await this.driverCall(call, "launch_app", app.bundleId ? { bundle_id: app.bundleId, session: DRIVER_SESSION } : { name: app.name, session: DRIVER_SESSION });
    const session = this.sessions.get(call.chat)?.get(app.bundleId || app.name);
    if (session) {
      // Another window can be in front now, so the points of the last image are not valid.
      session.closed ||= session.windowId !== null;
      session.windowId = null;
      session.snapshot = null;
    }
    this.markUsing(app, call);
    const windows = parseWindows(result);
    return ok(text(`Opened ${app.name} in the background${windows.length ? ` with ${windows.length} window${windows.length === 1 ? "" : "s"}` : ""}. Call app_screenshot to see it.`));
  }

  private async screenshot(input: Input, call: Call): Promise<ToolResult> {
    const app = this.grant(input, call, "read");
    const session = await this.target(app, input, call, true);
    this.markUsing(app, call);
    const args: Record<string, unknown> = { pid: session.pid, window_id: session.windowId, tree_format: "elements", session: DRIVER_SESSION };
    const scale = num(input, "scale");
    // The driver keeps clicks in the frame of the image it returns, so a smaller image needs no other change.
    args.max_dimension = scale !== undefined && scale > 0 && scale < 1 ? Math.max(200, Math.round(MAX_IMAGE_SIDE * scale)) : MAX_IMAGE_SIDE;
    const result = await this.driverCall(call, "get_window_state", args);
    session.closed = false;
    const parsed = parseSnapshot(result, session.windowId);
    const images = result.content.filter((p): p is ImageContent => p.type === "image");
    if (!parsed) return ok(...result.content);
    session.snapshot = parsed.snapshot;
    const header = `${app.name}, window ${session.windowId}. Act on an element with element_index, or on a point of the image with coordinate.`;
    if (parsed.truncated) parsed.lines.push("… The window has more elements. Use app_ax_find with title_contains or role to search.");
    return ok(...images, text([header, ...parsed.lines].join("\n")));
  }

  private elementToken(session: Session, index: number): { token: string; center: [number, number] | null } {
    const element = session.snapshot?.elements.get(index);
    if (!element) throw new ToolError(`There is no element ${index} in the latest screenshot of this window. Call app_screenshot again.`);
    return element;
  }

  /**
   * Glide the agent cursor to the point before an action on it, as Codex shows its model cursor.
   * cua-driver's daemon draws the cursor; the first move of a session also turns on its click ripple.
   */
  private async showCursor(call: Call, session: Session & { windowId: number }, at: [number, number] | null): Promise<void> {
    if (!at) return;
    if (!this.cursorStyled) {
      this.cursorStyled = true;
      await this.cursorCall(call, "set_agent_cursor_motion", { session: DRIVER_SESSION, effects: { ripple: "on", squish: "on", glow: "on" } });
    }
    await this.cursorCall(call, "move_cursor", { x: at[0], y: at[1], target: { kind: "window", pid: session.pid, window_id: session.windowId }, session: DRIVER_SESSION });
  }

  /** The cursor is only a picture, so a failure to draw it does not stop the action. */
  private async cursorCall(call: Call, tool: string, args: Record<string, unknown>): Promise<void> {
    call.signal.throwIfAborted();
    await this.driver.call(tool, args).catch(() => undefined);
    call.signal.throwIfAborted();
  }

  /** Resolve where an action points: an element or a coordinate. */
  private async aim(input: Input, session: Session & { windowId: number }, call: Call): Promise<Record<string, unknown>> {
    const index = num(input, "element_index");
    const coordinate = point(input, "coordinate");
    if (index !== undefined) {
      const element = this.elementToken(session, index);
      await this.showCursor(call, session, element.center);
      return { element_token: element.token };
    }
    if (coordinate) {
      await this.showCursor(call, session, coordinate);
      return { x: coordinate[0], y: coordinate[1], pid: session.pid, window_id: session.windowId };
    }
    throw new ToolError("Give coordinate or element_index. Take an app_screenshot first.");
  }

  private async click(input: Input, call: Call): Promise<ToolResult> {
    const button = str(input, "button") ?? "left";
    if (!["left", "right", "middle"].includes(button)) throw new ToolError("button must be left, right or middle.");
    const count = Math.min(Math.max(Math.floor(num(input, "count") ?? 1), 1), 3);
    const modifiers = Array.isArray(input.modifiers) ? input.modifiers.filter((m): m is string => typeof m === "string") : [];
    const app = this.grant(input, call, button === "left" && modifiers.length === 0 ? "click" : "full");
    const session = await this.target(app, input, call);
    this.markUsing(app, call);
    const aim = await this.aim(input, session, call);
    const args: Record<string, unknown> = { ...aim, button, session: DRIVER_SESSION };
    if (count > 1) args.count = count;
    if (modifiers.length) args.modifier = modifiers;
    await this.driverCall(call, "click", args);
    return ok(text(`Clicked${count > 1 ? ` ${count} times` : ""} in ${app.name}. Take an app_screenshot to check the result.`));
  }

  private async type(input: Input, call: Call): Promise<ToolResult> {
    const value = input.text;
    if (typeof value !== "string" || value === "") throw new ToolError("text is required.");
    const app = this.grant(input, call, "full");
    const session = await this.target(app, input, call);
    this.markUsing(app, call);
    const wantsAim = input.element_index !== undefined || input.coordinate !== undefined;
    const aim = wantsAim ? await this.aim(input, session, call) : { pid: session.pid, window_id: session.windowId };
    if (str(input, "mode") === "replace") {
      await this.driverCall(call, "hotkey", { keys: ["cmd", "a"], ...aim, session: DRIVER_SESSION });
    }
    // A point is a click that sets the focus. A second click would move the caret, so later pieces go to the focused field.
    const rest = "x" in aim ? { pid: session.pid, window_id: session.windowId } : aim;
    await this.typeChunks(value, async (chunk, first) => {
      await this.driverCall(call, "type_text", { text: chunk, ...(first ? aim : rest), session: DRIVER_SESSION });
    });
    return ok(text(`Typed ${value.length} characters in ${app.name}.`));
  }

  /** Send text in short pieces. An error after the first piece says how much went out, so the agent does not type it twice. */
  private async typeChunks(value: string, send: (chunk: string, first: boolean) => Promise<void>): Promise<void> {
    let sent = 0;
    for (const chunk of textChunks(value)) {
      try {
        await send(chunk, sent === 0);
      } catch (err) {
        if (sent === 0) throw err;
        throw new ToolError(`${(err as Error).message}\nAt least the first ${sent} of ${value.length} characters were typed. Take a screenshot before you type the rest.`);
      }
      sent += chunk.length;
    }
  }

  private async key(input: Input, call: Call): Promise<ToolResult> {
    const combo = str(input, "combo");
    if (!combo) throw new ToolError("combo is required, for example 'return' or 'cmd+s'.");
    const app = this.grant(input, call, "full");
    const session = await this.target(app, input, call);
    this.markUsing(app, call);
    const { modifiers, key } = parseCombo(combo);
    if (MODIFIERS.has(key)) throw new ToolError(`${combo} has no key after the modifiers. For the plus key, send shift+=, for example cmd+shift+=.`);
    const wantsAim = input.element_index !== undefined || input.coordinate !== undefined;
    const aim = wantsAim ? await this.aim(input, session, call) : { pid: session.pid, window_id: session.windowId };
    const repeat = Math.min(Math.max(Math.floor(num(input, "repeat") ?? 1), 1), 50);
    for (let i = 0; i < repeat; i++) {
      if (modifiers.length) await this.driverCall(call, "hotkey", { keys: [...modifiers, key], ...aim, session: DRIVER_SESSION });
      else await this.driverCall(call, "press_key", { key, ...aim, session: DRIVER_SESSION });
    }
    return ok(text(`Pressed ${combo}${repeat > 1 ? ` ${repeat} times` : ""} in ${app.name}.`));
  }

  private async scroll(input: Input, call: Call): Promise<ToolResult> {
    const dy = num(input, "dy") ?? 0;
    const dx = num(input, "dx") ?? 0;
    if ((dy === 0) === (dx === 0)) throw new ToolError("Give dy (positive scrolls down) or dx (positive scrolls right), not both.");
    const app = this.grant(input, call, "click");
    const session = await this.target(app, input, call);
    this.markUsing(app, call);
    const wantsAim = input.element_index !== undefined || input.coordinate !== undefined;
    const aim = wantsAim ? await this.aim(input, session, call) : { pid: session.pid, window_id: session.windowId };
    const [direction, amount] = dy !== 0 ? [dy > 0 ? "down" : "up", Math.abs(dy)] : [dx > 0 ? "right" : "left", Math.abs(dx)];
    await this.driverCall(call, "scroll", { direction, amount: Math.min(Math.max(Math.round(amount), 1), 50), ...aim, session: DRIVER_SESSION });
    return ok(text(`Scrolled ${direction} in ${app.name}.`));
  }

  private async drag(input: Input, call: Call): Promise<ToolResult> {
    const app = this.grant(input, call, "full");
    const from = point(input, "coordinate");
    const to = point(input, "to_coordinate");
    if (!from || !to) throw new ToolError("Give coordinate (the start) and to_coordinate (the end).");
    const session = await this.target(app, input, call);
    this.markUsing(app, call);
    await this.driverCall(call, "drag", { from_x: from[0], from_y: from[1], to_x: to[0], to_y: to[1], pid: session.pid, window_id: session.windowId, session: DRIVER_SESSION });
    return ok(text(`Dragged in ${app.name}.`));
  }

  private async zoom(input: Input, call: Call): Promise<ToolResult> {
    const app = this.grant(input, call, "read");
    const region = input.region;
    if (!Array.isArray(region) || region.length !== 4 || !region.every((n) => typeof n === "number" && Number.isFinite(n))) {
      throw new ToolError("region must be four numbers: [x0, y0, x1, y1].");
    }
    const [x1, y1, x2, y2] = region as number[];
    if (x2 <= x1 || y2 <= y1) throw new ToolError("region needs x1 > x0 and y1 > y0.");
    const session = await this.target(app, input, call);
    this.markUsing(app, call);
    const result = await this.driverCall(call, "zoom", { pid: session.pid, window_id: session.windowId, x1, y1, x2, y2, session: DRIVER_SESSION });
    return ok(...result.content);
  }

  private async menu(input: Input, call: Call): Promise<ToolResult> {
    const app = this.grant(input, call, "full");
    const path = input.path;
    if (!Array.isArray(path) || path.length === 0 || !path.every((p) => typeof p === "string" && p)) {
      throw new ToolError('path must list the menu labels, for example ["File", "Save As…"].');
    }
    const session = await this.target(app, input, call);
    this.markUsing(app, call);
    await this.driverCall(call, "invoke_menu", { pid: session.pid, window_id: session.windowId, path, session: DRIVER_SESSION });
    return ok(text(`Chose ${(path as string[]).join(" > ")} in ${app.name}.`));
  }

  private async axFind(input: Input, call: Call): Promise<ToolResult> {
    const app = this.grant(input, call, "read");
    const session = await this.target(app, input, call, true);
    this.markUsing(app, call);
    const title = str(input, "title_contains");
    const role = str(input, "role");
    const args: Record<string, unknown> = { pid: session.pid, window_id: session.windowId, tree_format: "elements", include_screenshot: false, max_elements: MAX_FIND_ELEMENTS, session: DRIVER_SESSION };
    if (title) args.query = title;
    const result = await this.driverCall(call, "get_window_state", args);
    const parsed = parseSnapshot(result, session.windowId, role);
    if (!parsed) return ok(...result.content.filter((p) => p.type === "text"));
    session.snapshot = parsed.snapshot;
    const lines = parsed.lines.length ? parsed.lines : ["No element matches."];
    if (session.closed) lines.unshift(`The window of your last screenshot closed or is not in use now. This is window ${session.windowId}. Call app_screenshot before you act on it.`);
    if (parsed.truncated) lines.push("… The search did not reach the end of the window, so an element can be missing here.");
    return ok(text(lines.join("\n")));
  }

  private async listWindows(input: Input, call: Call): Promise<ToolResult> {
    const app = this.grant(input, call, "read");
    const pid = await this.pidOf(app, call);
    const windows = parseWindows(await this.driverCall(call, "list_windows", { pid, session: DRIVER_SESSION }));
    const lines = windows.map((w) => `window_id ${w.windowId}: "${w.title}"${w.onScreen ? "" : " (not on screen)"}`);
    return ok(text(lines.join("\n") || `${app.name} has no window.`));
  }

  private async batch(input: Input, call: Call): Promise<ToolResult> {
    const actions = input.actions;
    if (!Array.isArray(actions) || actions.length === 0) throw new ToolError("actions must be a list of steps.");
    if (actions.length > MAX_BATCH) throw new ToolError(`A batch runs at most ${MAX_BATCH} steps.`);
    const tools: Record<string, string> = { click: "app_click", type: "app_type", key: "app_key", scroll: "app_scroll", screenshot: "app_screenshot", zoom: "app_zoom", drag: "app_drag", menu: "app_menu" };
    const content: (TextContent | ImageContent)[] = [];
    for (const [index, raw] of actions.entries()) {
      const step = record(raw);
      const tool = step && typeof step.action === "string" ? tools[step.action] : undefined;
      if (!step || !tool) {
        return { content: [...content, text(`Step ${index + 1}: action must be one of ${Object.keys(tools).join(", ")}.`), text(`The batch stopped at step ${index + 1}.`)], isError: true };
      }
      const { action: _action, ...rest } = step;
      const stepInput: Input = { ...rest, app: input.app };
      if (input.window_id !== undefined && stepInput.window_id === undefined) stepInput.window_id = input.window_id;
      const result = await this.attempt(tool, stepInput, call);
      content.push(text(`Step ${index + 1} (${step.action}):`), ...result.content);
      if (result.isError) return { content: [...content, text(`The batch stopped at step ${index + 1}.`)], isError: true };
    }
    return { content };
  }

  private async appRelease(input: Input, call: Call): Promise<ToolResult> {
    if (!str(input, "app")) {
      await this.release(call.chat);
      return ok(text("Released every app."));
    }
    const app = this.grant(input, call, "read");
    const sessions = this.sessions.get(call.chat);
    sessions?.delete(app.bundleId || app.name);
    if (!sessions?.size) {
      await this.release(call.chat);
    } else if (this.using?.chat === call.chat && this.using.bundleId === app.bundleId) {
      this.clearUsing();
      this.changed();
    }
    return ok(text(`Released ${app.name}.`));
  }

  private async requestFullControl(input: Input, call: Call): Promise<ToolResult> {
    if (this.screenChat === call.chat) return ok(text("You already have full-screen control in this chat. Call screenshot to see the screen."));
    if (this.screenChat !== null) throw new ToolError("Another chat has full-screen control now. Use the app_* tools, or try again later.");
    const allow = await this.ask(call, "screen", str(input, "reason") ?? "", []);
    if (!allow) return ok(text("The user denied full-screen control. Use the app_* tools, and do not ask again unless the user asks you to."));
    // Another chat can take the screen while the card waits.
    if (this.screenChat !== null && this.screenChat !== call.chat) throw new ToolError("Another chat took full-screen control first.");
    this.setScreen(call.chat);
    this.changed();
    return ok(
      text(
        "The user allowed full-screen control until the end of this turn. Call screenshot to see the whole screen. " +
          "The app in front, and the app whose window is under each point, must be allowed with request_access, at its tier. " +
          "Call release_full_control when you are done.",
      ),
    );
  }

  private async releaseFullControl(call: Call): Promise<ToolResult> {
    if (this.screenChat !== call.chat) return ok(text("This chat has no full-screen control."));
    this.setScreen(null);
    this.changed();
    return ok(text("Released full-screen control. The app_* tools still work for allowed apps."));
  }

  private holdScreen(call: Call): void {
    if (this.screenChat !== call.chat) throw new ToolError("This needs full-screen control. Call request_full_control first, or use the app_* tools.");
  }

  /**
   * Check full-screen input before it goes out. Keys go to the app in front, and
   * a pointer goes to the window under it, so both must be allowed in this chat
   * at the tier, and neither may be this app.
   *
   * Args:
   *   call: The running call.
   *   need: The tier that the input needs.
   *   points: Where a pointer presses or releases, in pixels of the latest screenshot.
   *
   * Returns:
   *   The app that gets the input.
   */
  private async screenApp(call: Call, need: Tier, points: [number, number][] = []): Promise<AccessApp> {
    this.holdScreen(call);
    const apps = await this.apps(call);
    const front = apps.find((a) => a.active);
    if (!front) throw new ToolError("No app is in front. Use the app_* tools for an allowed app; they work in the background.");
    if (isOwnApp(front, this.host)) throw new ToolError("Skynet is in front, and Skynet cannot control itself. Use the app_* tools for an allowed app; they work in the background.");
    const app = this.grantOf(front, call, need);
    if (points.length === 0) return app;

    const scale = this.screenScale;
    if (!scale) throw new ToolError("Call screenshot first, so that Skynet can check what is under the point.");
    const own = new Set(apps.filter((a) => a.pid && isOwnApp(a, this.host)).map((a) => a.pid));
    if (this.host.ownPid) own.add(this.host.ownPid);
    // Without a pid the driver lists only normal windows, so ask for this app's floating windows by pid.
    const floating: WindowInfo[] = [];
    for (const pid of own) {
      const windows = parseWindows(await this.driverCall(call, "list_windows", { pid, on_screen_only: true, session: DRIVER_SESSION }));
      floating.push(...windows.filter((w) => w.onScreen && w.layer !== 0));
    }
    const windows = parseWindows(await this.driverCall(call, "list_windows", { on_screen_only: true, session: DRIVER_SESSION })).filter((w) => w.onScreen);
    const hit = points.map((at) => {
      const spot: [number, number] = [at[0] * scale[0], at[1] * scale[1]];
      const where = `[${at.join(", ")}]`;
      const under = windows.filter((w) => covers(w, spot));
      const top = under.reduce<WindowInfo | null>((best, w) => (!best || (w.z ?? -1) > (best.z ?? -1) ? w : best), null);
      if (floating.some((w) => covers(w, spot)) || (top && own.has(top.pid))) throw new ToolError(`Skynet is under ${where}, and Skynet cannot control itself.`);
      // A window with no known process has pid 0, as an app that does not run.
      const found = top?.pid && under.every((w) => w.bounds && w.z !== null) ? apps.find((a) => a.pid === top.pid) : undefined;
      if (!found) throw new ToolError(`Skynet cannot tell which app is under ${where}, so it sent nothing. Use the app_* tools, for example app_menu for a menu.`);
      return this.grantOf(found, call, need);
    });
    return hit[0];
  }

  private async screenScreenshot(call: Call): Promise<ToolResult> {
    this.holdScreen(call);
    const result = await this.driverCall(call, "get_desktop_state", { max_image_dimension: MAX_IMAGE_SIDE, session: DRIVER_SESSION });
    const images = result.content.filter((p): p is ImageContent => p.type === "image");
    const screen = record(result.structuredContent);
    const [width, height] = [num(screen ?? {}, "screen_width"), num(screen ?? {}, "screen_height")];
    const [imageWidth, imageHeight] = [num(screen ?? {}, "screenshot_width"), num(screen ?? {}, "screenshot_height")];
    this.screenScale = width && height && imageWidth && imageHeight ? [width / imageWidth, height / imageHeight] : null;
    if (images.length === 0) throw new ToolError("The screen capture returned no image. Check the Screen Recording permission.");
    return ok(...images, text("The whole screen. Give coordinate in pixels of this image."));
  }

  private screenPoint(input: Input): [number, number] {
    const at = point(input, "coordinate");
    if (!at) throw new ToolError("coordinate is required: [x, y] in pixels of the latest screenshot.");
    return at;
  }

  private async screenClick(input: Input, call: Call): Promise<ToolResult> {
    const button = str(input, "button") ?? "left";
    if (!["left", "right", "middle"].includes(button)) throw new ToolError("button must be left, right or middle.");
    const count = Math.min(Math.max(Math.floor(num(input, "count") ?? 1), 1), 3);
    const modifiers = Array.isArray(input.modifiers) ? input.modifiers.filter((m): m is string => typeof m === "string").map((m) => KEY_ALIASES[m.trim().toLowerCase()] ?? m.trim().toLowerCase()) : [];
    const bad = modifiers.find((m) => !CLICK_MODIFIERS.includes(m));
    if (bad !== undefined) throw new ToolError(`${bad} is not a click modifier. Use ${CLICK_MODIFIERS.join(", ")}.`);
    const at = this.screenPoint(input);
    const app = await this.screenApp(call, button === "left" && modifiers.length === 0 ? "click" : "full", [at]);
    const args: Record<string, unknown> = { target: DESKTOP, x: at[0], y: at[1], button, session: DRIVER_SESSION };
    if (count > 1) args.count = count;
    if (modifiers.length) args.modifier = modifiers;
    await this.driverCall(call, "click", args);
    return ok(text(`Clicked${count > 1 ? ` ${count} times` : ""} on the screen, in ${app.name}. Take a screenshot to check the result.`));
  }

  private async screenType(input: Input, call: Call): Promise<ToolResult> {
    const value = input.text;
    if (typeof value !== "string" || value === "") throw new ToolError("text is required.");
    const app = await this.screenApp(call, "full");
    await this.typeChunks(value, async (chunk, first) => {
      // Another app can come to the front between two pieces.
      if (!first && (await this.screenApp(call, "full")) !== app) throw new ToolError(`${app.name} is no longer in front.`);
      await this.driverCall(call, "type_text", { target: DESKTOP, text: chunk, session: DRIVER_SESSION });
    });
    return ok(text(`Typed ${value.length} characters in ${app.name}.`));
  }

  private async screenKey(input: Input, call: Call): Promise<ToolResult> {
    const combo = str(input, "combo");
    if (!combo) throw new ToolError("combo is required, for example 'return' or 'cmd+s'.");
    const { modifiers, key } = parseCombo(combo);
    if (isSystemCombo({ modifiers, key })) {
      throw new ToolError(
        `${combo} is a system shortcut or not a known key, so full-screen control does not send it. ` +
          "To open an app, use open_application, then the app_* tools, which work in the background. To send this key to one allowed app, use app_key. " +
          "To see the screen, use screenshot. To enter a character, use type.",
      );
    }
    const app = await this.screenApp(call, "full");
    if (modifiers.length) await this.driverCall(call, "hotkey", { target: DESKTOP, keys: [...modifiers, key], session: DRIVER_SESSION });
    else await this.driverCall(call, "press_key", { target: DESKTOP, key, session: DRIVER_SESSION });
    return ok(text(`Pressed ${combo} in ${app.name}.`));
  }

  private async screenScroll(input: Input, call: Call): Promise<ToolResult> {
    const dy = num(input, "dy") ?? 0;
    const dx = num(input, "dx") ?? 0;
    if ((dy === 0) === (dx === 0)) throw new ToolError("Give dy (positive scrolls down) or dx (positive scrolls right), not both.");
    const at = this.screenPoint(input);
    const app = await this.screenApp(call, "click", [at]);
    const [direction, amount] = dy !== 0 ? [dy > 0 ? "down" : "up", Math.abs(dy)] : [dx > 0 ? "right" : "left", Math.abs(dx)];
    await this.driverCall(call, "scroll", { target: DESKTOP, x: at[0], y: at[1], direction, amount: Math.min(Math.max(Math.round(amount), 1), 50), session: DRIVER_SESSION });
    return ok(text(`Scrolled ${direction} in ${app.name}.`));
  }

  private async screenDrag(input: Input, call: Call): Promise<ToolResult> {
    const from = point(input, "coordinate");
    const to = point(input, "to_coordinate");
    if (!from || !to) throw new ToolError("Give coordinate (the start) and to_coordinate (the end).");
    const app = await this.screenApp(call, "full", [from, to]);
    await this.driverCall(call, "drag", { target: DESKTOP, from_x: from[0], from_y: from[1], to_x: to[0], to_y: to[1], session: DRIVER_SESSION });
    return ok(text(`Dragged on the screen, in ${app.name}.`));
  }

  /** Ask once for the clipboard in this chat; the grant lasts until the turn ends. */
  private async clipboardGrant(input: Input, call: Call): Promise<void> {
    if (this.clipboard.has(call.chat)) return;
    if (!(await this.oneCard(call, () => this.ask(call, "clipboard", str(input, "reason") ?? "", [])))) {
      throw new ToolError("The user denied clipboard access. Do not ask again unless the user asks you to.");
    }
    this.clipboard.add(call.chat);
    this.changed();
  }

  private async readClipboard(input: Input, call: Call): Promise<ToolResult> {
    await this.clipboardGrant(input, call);
    const result = await this.driverCall(call, "clipboard_read", { include_text: true, session: DRIVER_SESSION });
    // The driver's structured answer carries the text; its text part is the fallback for an older driver.
    const structured = record(result.structuredContent);
    const raw = structured?.text ?? structured?.plain_text;
    const value = typeof raw === "string" ? raw : result.content.filter((p): p is TextContent => p.type === "text").map((p) => p.text).join("\n");
    if (!value) return ok(text("The clipboard has no plain text."));
    const shown = value.length > MAX_CLIPBOARD_TEXT ? `${value.slice(0, MAX_CLIPBOARD_TEXT)}\n… ${value.length - MAX_CLIPBOARD_TEXT} more characters.` : value;
    return ok(text(`The clipboard text:\n${shown}`));
  }

  private async writeClipboard(input: Input, call: Call): Promise<ToolResult> {
    const value = input.text;
    if (typeof value !== "string") throw new ToolError("text is required.");
    if (value.length > MAX_CLIPBOARD_TEXT) throw new ToolError(`text is longer than ${MAX_CLIPBOARD_TEXT} characters.`);
    await this.clipboardGrant(input, call);
    await this.driverCall(call, "clipboard_write", { text: value, session: DRIVER_SESSION });
    return ok(text(`Put ${value.length} characters on the clipboard.`));
  }
}
