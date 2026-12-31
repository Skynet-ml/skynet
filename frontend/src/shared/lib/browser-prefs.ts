/**
 * The choices for the built-in browser of the Mac app: profiles, the start values
 * of a new tab, the search engine and recordings. They stay on this device, and
 * only values that differ from the default are stored. They have their own cookie,
 * beside that of `device-prefs.ts`: a cookie holds about 4 KB, and the profiles need it.
 */

import { useSyncExternalStore } from "react";

import { isSearchTemplate, SEARCH_ENGINES, type SearchEngine } from "./browser-address";
import { isLocalMode } from "./runtime-env";

/** A set of cookies and sign-ins of the built-in browser. */
export interface BrowserProfile {
  id: string;
  name: string;
}

/** The profiles that always exist. The app names them, so they are not stored. */
export const DEFAULT_PROFILE = "default";
export const INCOGNITO_PROFILE = "incognito";

export const PROFILE_NAME_MAX = 48;
const PROFILES_MAX = 24;
// Browsers drop a cookie over 4096 bytes without a word, and the choice would be gone at the next start.
const COOKIE_CHARS_MAX = 3800;

export const BROWSER_VIEWPORTS = {
  full: null,
  tablet: { width: 768, height: 1024 },
  phone: { width: 390, height: 844 },
} as const;
export type BrowserViewport = keyof typeof BROWSER_VIEWPORTS;

export const BROWSER_ZOOMS = [0.5, 0.75, 0.9, 1, 1.1, 1.25, 1.5, 2] as const;

export interface BrowserPrefs {
  /** The user's own profiles, without the two that always exist. */
  profiles: BrowserProfile[];
  /** The profile of a new tab. Never the private one. */
  defaultProfile: string;
  viewport: BrowserViewport;
  zoom: number;
  appearance: "system" | "light" | "dark";
  searchEngine: SearchEngine;
  /** The address of the own search engine, with `%s` for the words. */
  customSearchUrl: string;
  /** Show a small picture of the agent's page when no Browser tab shows it. */
  floatingPreview: boolean;
  /** The most pictures in one second of a recording. */
  recordingRate: 30 | 60;
  recordKeys: boolean;
  recordMouse: boolean;
}

export const DEFAULT_BROWSER_PREFS: BrowserPrefs = {
  profiles: [],
  defaultProfile: DEFAULT_PROFILE,
  viewport: "full",
  zoom: 1,
  appearance: "system",
  searchEngine: "duckduckgo",
  customSearchUrl: "",
  floatingPreview: true,
  recordingRate: 30,
  recordKeys: false,
  recordMouse: false,
};

const KEY = "app.prefs.browser";
const COOKIE = "app_browser_prefs";
const RECENT_KEY = "app.browser.recent";
const RECENT_MAX = 8;
const COOKIE_MAX_AGE = 60 * 60 * 24 * 365;
const KEYS = Object.keys(DEFAULT_BROWSER_PREFS) as Array<keyof BrowserPrefs>;

const isProfile = (value: unknown): value is BrowserProfile => {
  const { id, name } = (value ?? {}) as Record<string, unknown>;
  return (
    typeof id === "string" &&
    /^[A-Za-z0-9_-]{1,64}$/.test(id) &&
    id !== DEFAULT_PROFILE &&
    // The desktop app keeps nothing of a profile with such an id.
    !/^incognito(-|$)/.test(id) &&
    typeof name === "string" &&
    name.trim() !== "" &&
    name.length <= PROFILE_NAME_MAX
  );
};
const isFlag = (value: unknown) => typeof value === "boolean";
const oneOf =
  (...allowed: readonly unknown[]) =>
  (value: unknown) =>
    allowed.includes(value);

const VALID: Record<keyof BrowserPrefs, (value: unknown) => boolean> = {
  profiles: (v) =>
    Array.isArray(v) &&
    v.length <= PROFILES_MAX &&
    v.every(isProfile) &&
    new Set(v.map((p: BrowserProfile) => p.id)).size === v.length,
  defaultProfile: (v) => typeof v === "string",
  viewport: oneOf(...Object.keys(BROWSER_VIEWPORTS)),
  zoom: oneOf(...BROWSER_ZOOMS),
  appearance: oneOf("system", "light", "dark"),
  searchEngine: oneOf(...Object.keys(SEARCH_ENGINES), "custom"),
  customSearchUrl: (v) => typeof v === "string" && (v === "" || isSearchTemplate(v)),
  floatingPreview: isFlag,
  recordingRate: oneOf(30, 60),
  recordKeys: isFlag,
  recordMouse: isFlag,
};

/** Read stored choices. A field that is missing, old or invalid gets its default; the others stay. */
export function parseBrowserPrefs(raw: string | null): BrowserPrefs {
  let saved: Record<string, unknown> = {};
  try {
    const value: unknown = JSON.parse(raw ?? "{}");
    if (value && typeof value === "object") saved = value as Record<string, unknown>;
  } catch {
    // Not JSON: every field gets its default.
  }
  const picked = KEYS.filter((key) => key in saved && VALID[key](saved[key]));
  const prefs = {
    ...DEFAULT_BROWSER_PREFS,
    ...Object.fromEntries(picked.map((key) => [key, saved[key]])),
  } as BrowserPrefs;
  // A deleted profile, or the private one, cannot be the default.
  if (!prefs.profiles.some((p) => p.id === prefs.defaultProfile)) prefs.defaultProfile = DEFAULT_PROFILE;
  return prefs;
}

function readRaw(): string | null {
  try {
    const entry = document.cookie.split("; ").find((part) => part.startsWith(`${COOKIE}=`));
    if (entry) return decodeURIComponent(entry.slice(COOKIE.length + 1));
  } catch {
    // No cookies, or a broken one: localStorage still has a copy.
  }
  try {
    return window.localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

const listeners = new Set<() => void>();
let cache: BrowserPrefs | null = null;

/** The current choices, for code outside React. */
export function readBrowserPrefs(): BrowserPrefs {
  if (typeof window === "undefined") return DEFAULT_BROWSER_PREFS;
  cache ??= parseBrowserPrefs(readRaw());
  return cache;
}

/**
 * Save new choices. An invalid value changes nothing.
 *
 * Returns:
 *   False when the choices do not fit in the store, and then nothing changed.
 */
export function setBrowserPrefs(patch: Partial<BrowserPrefs>): boolean {
  const valid = Object.entries(patch).filter(([key, v]) => VALID[key as keyof BrowserPrefs]?.(v));
  const merged = { ...readBrowserPrefs(), ...Object.fromEntries(valid) };
  const next = parseBrowserPrefs(JSON.stringify(merged));
  const changed = KEYS.filter(
    (key) => JSON.stringify(next[key]) !== JSON.stringify(DEFAULT_BROWSER_PREFS[key]),
  );
  const raw = JSON.stringify(Object.fromEntries(changed.map((key) => [key, next[key]])));
  if (encodeURIComponent(raw).length > COOKIE_CHARS_MAX) return false;
  cache = next;
  try {
    window.localStorage.setItem(KEY, raw);
  } catch {
    // Storage is blocked: the choice lasts for this page only.
  }
  if (isLocalMode()) {
    try {
      document.cookie = `${COOKIE}=${encodeURIComponent(raw)};path=/;max-age=${COOKIE_MAX_AGE};samesite=lax`;
    } catch {
      // No cookies: localStorage keeps the choice for this port.
    }
  }
  listeners.forEach((listener) => listener());
  return true;
}

/** Add a profile. Null when there is no room for one more. */
export function addBrowserProfile(name: string): BrowserProfile | null {
  const { profiles } = readBrowserPrefs();
  const profile = { id: `p-${crypto.randomUUID().slice(0, 8)}`, name: name.trim().slice(0, PROFILE_NAME_MAX) };
  if (!isProfile(profile) || profiles.length >= PROFILES_MAX) return null;
  return setBrowserPrefs({ profiles: [...profiles, profile] }) ? profile : null;
}

let recent: string[] | null = null;

/** The last addresses that the user opened, newest first. */
function readRecent(): string[] {
  if (recent) return recent;
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(RECENT_KEY) ?? "[]");
    recent = Array.isArray(saved)
      ? saved.filter((url): url is string => typeof url === "string" && /^https?:/.test(url)).slice(0, RECENT_MAX)
      : [];
  } catch {
    recent = [];
  }
  return recent;
}

function writeRecent(next: string[]): void {
  recent = next;
  try {
    window.localStorage.setItem(RECENT_KEY, JSON.stringify(next));
  } catch {
    // Storage is blocked: the list lasts for this page only.
  }
  listeners.forEach((listener) => listener());
}

export const addRecentPage = (url: string): void => {
  if (!/^https?:/.test(url) || url.length > 2048 || readRecent()[0] === url) return;
  writeRecent([url, ...readRecent().filter((item) => item !== url)].slice(0, RECENT_MAX));
};
export const removeRecentPage = (url: string): void =>
  writeRecent(readRecent().filter((item) => item !== url));

function onStorage(event: StorageEvent): void {
  if (event.key !== KEY && event.key !== RECENT_KEY && event.key !== null) return;
  cache = null;
  recent = null;
  listeners.forEach((listener) => listener());
}

// Never removed: with an old cache, the next save would erase the choices of another window.
if (typeof window !== "undefined") window.addEventListener?.("storage", onStorage);

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

/** The current choices; the component renders again when one changes. */
export const useBrowserPrefs = (): BrowserPrefs =>
  useSyncExternalStore(subscribe, readBrowserPrefs, () => DEFAULT_BROWSER_PREFS);

const NO_PAGES: string[] = [];
export const useRecentPages = (): string[] =>
  useSyncExternalStore(subscribe, readRecent, () => NO_PAGES);
