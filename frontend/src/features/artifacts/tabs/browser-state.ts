/*
 * The Browser tab's link to the Mac app's built-in browser. The desktop main
 * process owns the pages; the tab shows the active page at the box it sends,
 * and sends the user's commands. In a web browser there is no bridge.
 */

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
}

/** Why an import failed. Each code has its own message. */
export type ImportErrorCode = "keychain" | "nostore" | "locked" | "eperm" | "timeout" | "failed";

/** What the import needs to know before it opens. */
export interface ImportInfo {
  supported: boolean;
  sources?: ImportSource[];
  records?: ImportRecord[];
  /** True when the first-run card may show now. */
  prompt?: boolean;
  lastSource?: string | null;
  touchId?: boolean;
}

/** The consent question, in the user's language, for the native dialog or Touch ID. */
export interface ConsentTexts {
  message: string;
  detail: string;
  ok: string;
  cancel: string;
  reason: string;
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
}

/** A command from the user to the built-in browser. The desktop app runs it (`AgentBrowser.command`). */
export type BrowserCommand =
  | { type: "back" | "forward" | "stop" | "stop-agent" | "reopen" }
  /** A new tab opens `url`, else the home page. `home` tells the desktop app which page that is. */
  | { type: "new"; url?: string }
  | { type: "home"; url: string }
  | { type: "navigate"; url: string }
  | { type: "reload" | "close"; tabId?: string }
  | { type: "select" | "takeover"; tabId: string }
  | { type: "select-index"; index: number }
  /** The zoom of the page that shows; the desktop app limits it. */
  | { type: "zoom"; factor: number }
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
  importRemove?: (sites: string[] | null) => Promise<ImportRecord[]>;
  importPrompt?: (action: "snooze" | "dismiss") => Promise<void>;
  clearData?: () => Promise<void>;
  openPrivacySettings?: () => Promise<void>;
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
    });
  }
  const driving = tabs.some((t) => t.tabId === value.driving) ? (value.driving as string) : null;
  const ask = (value.typeIn ?? {}) as Record<string, unknown>;
  const typeIn =
    typeof ask.turn === "number" && tabs.some((t) => t.tabId === ask.tabId)
      ? { tabId: ask.tabId as string, turn: ask.turn }
      : null;
  return {
    tabs,
    canGoBack: value.canGoBack === true,
    canGoForward: value.canGoForward === true,
    driving,
    typeIn,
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
  return a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height;
}

/**
 * Map a key press in the Browser pane to Chrome's tab key (Cmd+T, Cmd+W,
 * Cmd+Shift+T, Cmd+1 to Cmd+9, Ctrl+Tab and Ctrl+Shift+Tab).
 *
 * Args:
 *   event: The key event. `primary` is Cmd on macOS and Ctrl elsewhere.
 *
 * Returns:
 *   The command, or null for a key that is not a tab key.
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
  if (event.shiftKey) return null;
  if (key === "w") return { type: "close" };
  if (/^[1-9]$/.test(key)) return { type: "select-index", index: Number(key) };
  return null;
}
