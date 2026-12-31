/*
 * The Browser tab's link to the Mac app's built-in browser. The desktop main
 * process owns the pages; the tab shows the active page at the box it sends,
 * and sends the user's commands. In a web browser there is no bridge.
 */
import type { KeyCommand } from "@/shared/lib/key-rules";

export type ColorScheme = "system" | "light" | "dark";

/** One page tab of the built-in browser. */
export interface BrowserPage {
  tabId: string;
  url: string;
  title: string;
  /** The site's icon as a small data URL; null without one, and from an older desktop app. */
  icon: string | null;
  active: boolean;
  loading: boolean;
  /** The page is in the agent's "Skynet" tab group: the agent opened or used it. */
  agent: boolean;
  /** The tab opened for one address, such as a link or a popup. Always false from an older desktop app. */
  addressed: boolean;
  /** The page zoom, where 1 is the page's own size; null from an older desktop app, which has none. */
  zoom: number | null;
  /** The colors that the page is asked for; missing from an older desktop app, which has no choice. */
  colorScheme?: ColorScheme;
  /** The browser profile that keeps the page's sign-ins; missing for the default one. */
  profile?: string;
  /** The page keeps nothing after the app closes. */
  incognito?: true;
  /** The chat whose agent opened the page. */
  chat?: string;
  /** The agent opened the page with "do not show". */
  quiet?: true;
  /** The agent itself asked to show the page. Each request has its own number. */
  asked?: number;
}

/** The desktop app sends at most 128 KB of image, which is about 175,000 characters. */
const MAX_ICON_CHARS = 180_000;

/** Take an icon only as the image data that the desktop app checks, so this window never loads an address that a page chose. */
const iconOf = (raw: unknown): string | null =>
  typeof raw === "string" &&
  raw.length <= MAX_ICON_CHARS &&
  /^data:image\/(?:png|x-icon);base64,[A-Za-z0-9+/]+=*$/.test(raw)
    ? raw
    : null;

/** The most pages the desktop app keeps; `MAX_TABS` in `desktop/src/main/agent-browser.ts`. */
const MAX_PAGES = 12;

/** Whether one more Browser tab can get no page of its own. */
export const browsersFull = (tabs: ReadonlyArray<{ kind: string }>) =>
  tabs.filter((t) => t.kind === "browser").length >= MAX_PAGES;

/** What the Browser tab shows. */
export interface BrowserState {
  tabs: BrowserPage[];
  canGoBack: boolean;
  canGoForward: boolean;
  /** The page that the agent uses now, or null. */
  driving: string | null;
  /**
   * The page whose address bar must take the cursor, because the user pressed a tab key in a page.
   * Each key has its own `turn`. Always null from an older desktop app.
   */
  typeIn: { tabId: string; turn: number } | null;
  /** The page whose find bar must open, because the user pressed the find key in a page. */
  findIn?: { tabId: string; turn: number };
  /** The place among the matches of the find bar's words, and how many there are. */
  found?: { at: number; count: number };
}

/** The kind of a sensitive site. Sensitive sites go first in the list and get a badge. */
export type ImportSiteKind = "bank" | "email" | "signin";

/** One site with cookies in a browser profile. The list carries no cookie values. */
export interface ImportSite {
  site: string;
  count: number;
  /** Unix seconds of the latest access, or 0. */
  lastAccess: number;
  kind?: ImportSiteKind;
}

/** One browser profile that the import can read. */
export interface ImportSource {
  id: string;
  browser: string;
  browserName: string;
  profileName: string;
}

/** One site that the user imported, and when (Unix ms). */
export interface ImportRecord {
  site: string;
  importedAt: number;
  /** The browser profile that got the cookies; missing for the default one. */
  profile?: string;
}

/** Why an import failed. Each code has its own message. */
export type ImportErrorCode =
  | "keychain"
  | "nostore"
  | "locked"
  | "eperm"
  | "timeout"
  | "policy"
  | "failed";

/** What the import needs to know before it opens. */
export interface ImportInfo {
  supported: boolean;
  sources?: ImportSource[];
  records?: ImportRecord[];
  /** True when the first-run card may show now. */
  prompt?: boolean;
  lastSource?: string | null;
  touchId?: boolean;
  /** The import can go into a chosen profile. An older desktop app always uses the default one. */
  profiles?: boolean;
}

/** The consent question, in the user's language, for the native dialog or Touch ID. */
export interface ConsentTexts {
  message: string;
  detail: string;
  ok: string;
  cancel: string;
  reason: string;
  /** The profile that gets the cookies; missing for the default one. */
  profile?: string;
}

/** The site list after consent, with the single-use ticket that the import needs. */
export type ImportSitesResult =
  | { ticket: string; browserName: string; profileName: string; sites: ImportSite[] }
  | { cancelled: true }
  | { error: ImportErrorCode };

/** The result of an import. */
export type ImportRunResult =
  | { imported: number; sites: string[]; failedSites: string[]; browserName: string }
  | { error: ImportErrorCode; browserName?: string };

/**
 * Tick a site in the list when it opens.
 * Every site starts ticked, sensitive ones too, so one click imports the whole profile.
 */
export function defaultChecked(_site: ImportSite): boolean {
  return true;
}

/** A box in the window, in CSS pixels. */
export interface BrowserBounds {
  x: number;
  y: number;
  width: number;
  height: number;
  /** Draw the whole page small, as a picture of it. */
  mini?: true;
}

/** How a new tab starts, in the words of the desktop app. */
export interface BrowserTabDefaults {
  profile: string;
  zoom: number;
  colorScheme: "system" | "light" | "dark";
  viewport: { width: number; height: number } | null;
}

/** The part of a page that the user pointed at. The picture is PNG data in base64. */
export interface PickedElement {
  selector: string;
  tag: string;
  text: string;
  url: string;
  title: string;
  image: string | null;
}

/** What the desktop app sends while it records a page. The picture is JPEG data in base64. */
export type BrowserRecordingEvent =
  | { type: "frame"; tabId: string; data: string; width: number; height: number }
  | { type: "key"; tabId: string; label: string }
  | { type: "press"; tabId: string; x: number; y: number }
  | { type: "ended"; tabId: string };

/** A command from the user to the built-in browser. The desktop app runs it (`AgentBrowser.command`). */
export type BrowserCommand =
  | { type: "back" | "forward" | "stop" | "stop-agent" | "reopen" }
  /** The user pressed the find or the address key; the desktop app answers with `findIn` or `typeIn`. */
  | { type: "ask-find" | "ask-address" }
  /** A new tab opens `url`, else the home page. `home` tells the desktop app which page that is. */
  | { type: "new"; url?: string; profile?: string }
  | { type: "home"; url: string }
  | { type: "navigate"; url: string }
  | { type: "reload" | "close"; tabId?: string }
  | { type: "select" | "takeover"; tabId: string }
  | { type: "select-index"; index: number }
  /** The zoom of the page that shows; the desktop app limits it. */
  | { type: "zoom"; factor: number }
  /** The colors that the page is asked for. "system" follows the computer. */
  | { type: "color-scheme"; scheme: ColorScheme }
  /** One zoom step in or out; 0 is the page's own size. */
  | { type: "zoom-step"; step: 1 | -1 | 0 }
  /** Find the words in the page that shows; empty words end the search. */
  | { type: "find"; text: string; forward: boolean }
  /** The pane of this chat shows the page, so the chat's agent may use it. */
  | { type: "share"; tabId: string; chat: string }
  | { type: "select-step"; step: 1 | -1 };

/** The Mac preload bridge for the built-in browser (`desktop/src/preload`). */
export interface BrowserBridge {
  state: () => Promise<unknown>;
  command: (command: BrowserCommand) => Promise<{ ok?: true; error?: string }>;
  setBounds: (bounds: BrowserBounds | null) => Promise<void>;
  onChanged: (listener: (state: unknown) => void) => () => void;
  /** Cookie import (macOS). Older desktop builds lack these. */
  importInfo?: () => Promise<ImportInfo>;
  importSites?: (source: string, texts: ConsentTexts) => Promise<ImportSitesResult>;
  importRun?: (ticket: string, sites: string[]) => Promise<ImportRunResult>;
  /** Null removes every import; a plain list is for the default profile. */
  importRemove?: (
    sites: string[] | { sites: string[]; profile: string } | null,
  ) => Promise<ImportRecord[]>;
  importPrompt?: (action: "snooze" | "dismiss") => Promise<void>;
  clearData?: () => Promise<void>;
  openPrivacySettings?: () => Promise<void>;
  /** Older desktop builds lack these too. */
  setDefaults?: (defaults: BrowserTabDefaults) => Promise<void>;
  /** The texts of the app's own questions about a page; see `browser-texts.ts`. */
  setTexts?: (texts: unknown) => Promise<void>;
  /** The user's keys for a page that has focus; null keeps the fixed keys. */
  setKeys?: (keys: ReadonlyArray<{ command: string; key: string }> | null) => Promise<void>;
  clearProfile?: (id: string) => Promise<void>;
  /** The user points at a part of the page; null when they stop. */
  pick?: () => Promise<PickedElement | null>;
  cancelPick?: () => Promise<void>;
  record?: (options: {
    on: boolean;
    keys: boolean;
    mouse: boolean;
  }) => Promise<{ ok?: true; tabId?: string; error?: string }>;
  onRecording?: (listener: (event: BrowserRecordingEvent) => void) => () => void;
}

export const EMPTY_BROWSER: BrowserState = {
  tabs: [],
  canGoBack: false,
  canGoForward: false,
  driving: null,
  typeIn: null,
};

/**
 * Return the Mac preload bridge for the built-in browser.
 *
 * Returns:
 *   The bridge, or null in a web browser and in a desktop app without the browser.
 */
export function browserBridge(): BrowserBridge | null {
  if (typeof window === "undefined") return null;
  const desktop = (window as unknown as { skynetDesktop?: { browser?: BrowserBridge } })
    .skynetDesktop;
  return desktop?.browser ?? null;
}

/**
 * Read the state that the desktop app sends, and drop anything malformed.
 *
 * Args:
 *   raw: The value from the bridge.
 *
 * Returns:
 *   The state; an empty state for a value that is not one.
 */
export function parseBrowserState(raw: unknown): BrowserState {
  if (!raw || typeof raw !== "object") return EMPTY_BROWSER;
  const value = raw as Record<string, unknown>;
  const tabs: BrowserPage[] = [];
  for (const item of Array.isArray(value.tabs) ? value.tabs : []) {
    if (!item || typeof item !== "object") continue;
    const tab = item as Record<string, unknown>;
    if (typeof tab.tabId !== "string" || !tab.tabId) continue;
    tabs.push({
      tabId: tab.tabId,
      url: typeof tab.url === "string" ? tab.url : "",
      title: typeof tab.title === "string" ? tab.title : "",
      icon: iconOf(tab.icon),
      active: tab.active === true,
      loading: tab.loading === true,
      agent: tab.agent === true,
      addressed: tab.addressed === true,
      zoom: typeof tab.zoom === "number" && Number.isFinite(tab.zoom) ? tab.zoom : null,
      ...((tab.colorScheme === "system" ||
        tab.colorScheme === "light" ||
        tab.colorScheme === "dark") && { colorScheme: tab.colorScheme }),
      ...(typeof tab.profile === "string" && { profile: tab.profile }),
      ...(tab.incognito === true && { incognito: true as const }),
      ...(typeof tab.chat === "string" && { chat: tab.chat }),
      ...(tab.quiet === true && { quiet: true as const }),
      ...(typeof tab.asked === "number" && { asked: tab.asked }),
    });
  }
  const driving = tabs.some((t) => t.tabId === value.driving) ? (value.driving as string) : null;
  const askOf = (item: unknown) => {
    const ask = (item ?? {}) as Record<string, unknown>;
    return typeof ask.turn === "number" && tabs.some((t) => t.tabId === ask.tabId)
      ? { tabId: ask.tabId as string, turn: ask.turn }
      : null;
  };
  const typeIn = askOf(value.typeIn);
  const findIn = askOf(value.findIn);
  const { at, count } = (value.found ?? {}) as Record<string, unknown>;
  return {
    tabs,
    canGoBack: value.canGoBack === true,
    canGoForward: value.canGoForward === true,
    driving,
    typeIn,
    ...(findIn && { findIn }),
    ...(typeof at === "number" && typeof count === "number" && { found: { at, count } }),
  };
}

const BLANK = "about:blank";

/**
 * Give the text that the address bar shows for a page.
 *
 * Args:
 *   url: The page's address.
 *
 * Returns:
 *   The address, or an empty bar for a blank page.
 */
export function addressText(url: string): string {
  return url === BLANK ? "" : url;
}

/**
 * Give a page tab's label.
 *
 * Args:
 *   page: The page tab.
 *
 * Returns:
 *   Its title, else its host, else its address; empty for a tab with no page yet.
 */
export function pageLabel(page: BrowserPage): string {
  const title = page.title.trim();
  // Chromium names a page with no title by its address.
  if (title && title !== BLANK) return title;
  if (!addressText(page.url)) return "";
  try {
    return new URL(page.url).host || page.url;
  } catch {
    return page.url;
  }
}

/**
 * Split an address into the host part, which the address bar shows strong,
 * and the rest, which it shows muted, like Chrome.
 *
 * Args:
 *   url: The page's address.
 *
 * Returns:
 *   The host and the rest, or null for an address that is not http(s).
 */
export function splitAddress(url: string): { host: string; rest: string } | null {
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return null;
    const rest = `${parsed.pathname === "/" ? "" : parsed.pathname}${parsed.search}${parsed.hash}`;
    return { host: parsed.host, rest };
  } catch {
    return null;
  }
}

/**
 * Turn the page box's place on screen into the bounds that the desktop app takes.
 *
 * Args:
 *   rect: The box from `getBoundingClientRect`.
 *
 * Returns:
 *   Whole-pixel bounds, or null when the box is hidden or empty, so the page hides too.
 */
export function boundsOf(rect: {
  left: number;
  top: number;
  width: number;
  height: number;
}): BrowserBounds | null {
  const width = Math.floor(rect.width);
  const height = Math.floor(rect.height);
  if (width < 1 || height < 1) return null;
  return { x: Math.round(rect.left), y: Math.round(rect.top), width, height };
}

/**
 * Check that two bounds are the same box.
 *
 * Args:
 *   a: One bounds, or null.
 *   b: The other bounds, or null.
 *
 * Returns:
 *   True when both are null or both name the same box.
 */
export function sameBounds(a: BrowserBounds | null, b: BrowserBounds | null): boolean {
  if (!a || !b) return a === b;
  return (
    a.x === b.x &&
    a.y === b.y &&
    a.width === b.width &&
    a.height === b.height &&
    a.mini === b.mini
  );
}

/**
 * Map a key press in the Browser pane to Chrome's key (Cmd+T, Cmd+W,
 * Cmd+Shift+T, Cmd+1 to Cmd+9, Ctrl+Tab and Ctrl+Shift+Tab; Cmd+F, Cmd+L,
 * Cmd+R and the zoom keys).
 *
 * Args:
 *   event: The key event. `primary` is Cmd on macOS and Ctrl elsewhere.
 *
 * Returns:
 *   The command, or null for a key that is not one of these.
 */
export function tabShortcut(event: {
  key: string;
  primary: boolean;
  ctrlKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
}): BrowserCommand | null {
  const key = event.key.toLowerCase();
  if (event.ctrlKey && key === "tab" && !event.altKey) {
    return { type: "select-step", step: event.shiftKey ? -1 : 1 };
  }
  if (!event.primary || event.altKey) return null;
  if (key === "t") return event.shiftKey ? { type: "reopen" } : { type: "new" };
  // Many keyboards have the plus sign on Shift.
  if (key === "+" || key === "=") return { type: "zoom-step", step: 1 };
  if (event.shiftKey) return null;
  if (key === "w") return { type: "close" };
  if (key === "-") return { type: "zoom-step", step: -1 };
  if (key === "0") return { type: "zoom-step", step: 0 };
  if (key === "f") return { type: "ask-find" };
  if (key === "l") return { type: "ask-address" };
  if (key === "r") return { type: "reload" };
  if (/^[1-9]$/.test(key)) return { type: "select-index", index: Number(key) };
  return null;
}

/** What each command of the user's keys does in the pane. */
export const PAGE_COMMANDS: Readonly<Partial<Record<KeyCommand, BrowserCommand>>> = {
  "preview.refresh": { type: "reload" },
  "preview.focusUrl": { type: "ask-address" },
  "preview.find": { type: "ask-find" },
  "preview.zoomIn": { type: "zoom-step", step: 1 },
  "preview.zoomOut": { type: "zoom-step", step: -1 },
  "preview.resetZoom": { type: "zoom-step", step: 0 },
};
