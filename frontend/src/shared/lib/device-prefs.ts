/**
 * Personal choices for the chat, the terminal, the built-in browser and alerts.
 * They stay on this device, because they depend on its screen, keyboard and
 * microphone. Only values that differ from the default are stored.
 *
 * The Mac app also keeps them in a cookie: its web port can change between
 * launches, and a cookie is scoped by host, not port (SKY-358). A website visit
 * writes no cookie, so the choices never go to the hosted server.
 */

import { useSyncExternalStore } from "react";

import {
  CHAT_SIZE_MAX,
  CHAT_SIZE_MIN,
  CHAT_WIDTHS,
  CONTRAST_MAX,
  CONTRAST_MIN,
  DEVICE_PREFS_COOKIE,
  DEVICE_PREFS_KEY,
  MOTION_EVENT,
} from "./device-prefs-script";
import { isLocalMode } from "./runtime-env";

export { CHAT_SIZE_MAX, CHAT_SIZE_MIN };
export const DEFAULT_CHAT_SIZE = 14;
export const SCROLLBACK_LINES = [1000, 5000, 20000, 50000] as const;
const TEXT_MAX = 500;

export interface DevicePrefs {
  /** The key that sends a message; the other of Enter and Cmd/Ctrl+Enter adds a line or acts mid-turn. */
  sendKey: "enter" | "mod-enter";
  /** What a message does while the agent works. */
  followUp: "queue" | "steer";
  suggestions: boolean;
  /** Offer to compact a large Claude Code chat before the first message after a long break. */
  compactIdle: boolean;
  /** Local CLI chats: the CLI compacts a chat beside the turn, while the user continues to work. */
  compactInBackground: boolean;
  /** The microphone's label, not its id: a browser makes a new id for each port. Empty is the system's. */
  microphone: string;
  /** The language of offline dictation in the desktop app. Empty is the app's language. */
  dictationLanguage: string;
  /** The text size of chat messages, in px. */
  chatSize: number;
  keepStepsOpen: boolean;
  showThinking: boolean;
  reduceMotion: "system" | "on";
  cursorStyle: "block" | "bar" | "underline";
  cursorBlink: boolean;
  scrollback: number;
  copyOnSelect: boolean;
  /** When a finished reply sends a system notification. */
  notifyChat: "never" | "away" | "always";
  notifySound: boolean;
  /** The page that a new tab of the built-in browser opens. Empty is the New tab page. */
  browserHome: string;
  /** Where a link in a chat opens. */
  linkTarget: "system" | "app";
  /** Where a click on a file link in a chat shows the file. */
  fileLinkTarget: "panel" | "dialog";
  /** A double-click on inline code selects the whole snippet, not one word. */
  selectInlineCode: boolean;
  /** How the chat's changes show a diff: one column, or old and new side by side. */
  diffLayout: "unified" | "split";
  /** How wide the messages and the composer grow on a large screen. */
  chatWidth: keyof typeof CHAT_WIDTHS;
  /** The clock of the times in a chat. "locale" is the clock of the app's language. */
  timeFormat: "locale" | "12-hour" | "24-hour";
  /** Draw formulas. Off shows their TeX source. */
  renderMath: boolean;
  /** Open a chat with the user's last message at the top, not at the end of the reply. */
  openAtLastMessage: boolean;
  /** What a screen reader hears from the open chat. */
  announcements: "status" | "messages" | "everything";
  /** Start the window title with the status and the name of the open chat. */
  statusInWindowTitle: boolean;
  /** How strong text and lines are, in percent. */
  contrast: number;
  /** Cover private details on the screen, for screen sharing. */
  coverPrivate: boolean;
  /** What the local chats may send about their use later. Nothing reads it to send: no receiver exists yet. */
  localUsageData: "off" | "minimal" | "full";
}

export const DEFAULT_DEVICE_PREFS: DevicePrefs = {
  sendKey: "enter",
  followUp: "queue",
  suggestions: true,
  compactIdle: true,
  compactInBackground: false,
  microphone: "",
  dictationLanguage: "",
  chatSize: DEFAULT_CHAT_SIZE,
  keepStepsOpen: false,
  showThinking: false,
  reduceMotion: "system",
  cursorStyle: "bar",
  cursorBlink: true,
  scrollback: 5000,
  copyOnSelect: false,
  notifyChat: "away",
  notifySound: true,
  browserHome: "",
  linkTarget: "system",
  fileLinkTarget: "panel",
  selectInlineCode: false,
  diffLayout: "unified",
  chatWidth: "comfortable",
  timeFormat: "locale",
  renderMath: true,
  openAtLastMessage: false,
  announcements: "status",
  statusInWindowTitle: false,
  contrast: 100,
  coverPrivate: false,
  localUsageData: "off",
};

const COOKIE_MAX_AGE = 60 * 60 * 24 * 365;

const oneOf =
  (...allowed: readonly unknown[]) =>
  (value: unknown) =>
    allowed.includes(value);
const isFlag = (value: unknown) => typeof value === "boolean";

/**
 * Turn what the user typed for the home page into a full web address.
 *
 * Args:
 *   raw: The typed text. A bare host gets `https://`.
 *
 * Returns:
 *   The address, an empty string for an empty field, or null when it is not a web page.
 */
export function homePageUrl(raw: string): string | null {
  const text = raw.trim();
  if (!text) return "";
  const local = /^(localhost|127\.0\.0\.1|\[::1\])([:/]|$)/i.test(text);
  const full = /^[a-z][a-z\d+.-]*:\/\//i.test(text) ? text : `${local ? "http" : "https"}://${text}`;
  try {
    const url = new URL(full);
    if (url.protocol !== "http:" && url.protocol !== "https:") return null;
    if (url.username || url.password || /\s/.test(text) || url.href.length > TEXT_MAX) return null;
    return url.href;
  } catch {
    return null;
  }
}

const VALID: Record<keyof DevicePrefs, (value: unknown) => boolean> = {
  sendKey: oneOf("enter", "mod-enter"),
  followUp: oneOf("queue", "steer"),
  suggestions: isFlag,
  compactIdle: isFlag,
  compactInBackground: isFlag,
  microphone: (v) => typeof v === "string" && v.length <= TEXT_MAX,
  dictationLanguage: (v) => typeof v === "string" && /^([a-z]{2,3})?$/.test(v),
  chatSize: (v) => typeof v === "number" && v >= CHAT_SIZE_MIN && v <= CHAT_SIZE_MAX,
  keepStepsOpen: isFlag,
  showThinking: isFlag,
  reduceMotion: oneOf("system", "on"),
  cursorStyle: oneOf("block", "bar", "underline"),
  cursorBlink: isFlag,
  scrollback: oneOf(...SCROLLBACK_LINES),
  copyOnSelect: isFlag,
  notifyChat: oneOf("never", "away", "always"),
  notifySound: isFlag,
  browserHome: (v) => typeof v === "string" && homePageUrl(v) === v,
  linkTarget: oneOf("system", "app"),
  fileLinkTarget: oneOf("panel", "dialog"),
  selectInlineCode: isFlag,
  diffLayout: oneOf("unified", "split"),
  chatWidth: oneOf(...Object.keys(CHAT_WIDTHS)),
  timeFormat: oneOf("locale", "12-hour", "24-hour"),
  renderMath: isFlag,
  openAtLastMessage: isFlag,
  announcements: oneOf("status", "messages", "everything"),
  statusInWindowTitle: isFlag,
  contrast: (v) => typeof v === "number" && v >= CONTRAST_MIN && v <= CONTRAST_MAX,
  coverPrivate: isFlag,
  localUsageData: oneOf("off", "minimal", "full"),
};

const KEYS = Object.keys(DEFAULT_DEVICE_PREFS) as Array<keyof DevicePrefs>;

/**
 * Read stored choices. A field that is missing, old or invalid gets its default; the others stay.
 *
 * Args:
 *   raw: The stored JSON, or null.
 *
 * Returns:
 *   A complete set of choices.
 */
export function parseDevicePrefs(raw: string | null): DevicePrefs {
  let saved: Record<string, unknown> = {};
  try {
    const value: unknown = JSON.parse(raw ?? "{}");
    if (value && typeof value === "object") saved = value as Record<string, unknown>;
  } catch {
    // Not JSON: every field gets its default.
  }
  const picked = KEYS.filter((key) => key in saved && VALID[key](saved[key]));
  return {
    ...DEFAULT_DEVICE_PREFS,
    ...Object.fromEntries(picked.map((key) => [key, saved[key]])),
  };
}

function readRaw(): string | null {
  try {
    const prefix = `${DEVICE_PREFS_COOKIE}=`;
    const entry = document.cookie.split("; ").find((part) => part.startsWith(prefix));
    if (entry) return decodeURIComponent(entry.slice(prefix.length));
  } catch {
    // No cookies, or a broken one: localStorage still has a copy.
  }
  try {
    return window.localStorage.getItem(DEVICE_PREFS_KEY);
  } catch {
    return null;
  }
}

const listeners = new Set<() => void>();
let cache: DevicePrefs | null = null;

/** The current choices, for code outside React and for event handlers. */
export function readDevicePrefs(): DevicePrefs {
  if (typeof window === "undefined") return DEFAULT_DEVICE_PREFS;
  cache ??= parseDevicePrefs(readRaw());
  return cache;
}

const SOUND_CACHE = "device-prefs";
const SOUND_OFF_URL = "/prefs/notify-sound-off";
let soundWrite: Promise<unknown> = Promise.resolve();

/**
 * Store the sound choice where the web push worker (`public/sw.js`) reads it, because a worker
 * has no localStorage. An entry means off; no entry means on. The writes run one by one, so the
 * last choice stays.
 */
function storeSoundForWorker(): void {
  if (typeof caches === "undefined") return;
  soundWrite = soundWrite
    .then(async () => {
      if (readDevicePrefs().notifySound) return caches.delete(SOUND_CACHE);
      const cache = await caches.open(SOUND_CACHE);
      return cache.put(SOUND_OFF_URL, new Response("off"));
    })
    .catch(() => undefined);
}

/** Put the choices that CSS and `matchMedia` read on the page's root element. */
function applyToPage(prefs: DevicePrefs): void {
  const root = document.documentElement;
  if (prefs.chatSize === DEFAULT_CHAT_SIZE) root.style.removeProperty("--chat-font-size");
  else root.style.setProperty("--chat-font-size", `${prefs.chatSize / 16}rem`);
  const width = CHAT_WIDTHS[prefs.chatWidth];
  if (width) root.style.setProperty("--chat-width", width);
  else root.style.removeProperty("--chat-width");
  root.toggleAttribute("data-reduce-motion", prefs.reduceMotion === "on");
  root.toggleAttribute("data-contrast", prefs.contrast !== DEFAULT_DEVICE_PREFS.contrast);
  root.style.setProperty("--contrast", String(prefs.contrast));
  window.dispatchEvent(new Event(MOTION_EVENT));
}

/**
 * Save new choices. They apply at once in every open window of this origin.
 *
 * Args:
 *   patch: The fields to change. An invalid value changes nothing.
 */
export function setDevicePrefs(patch: Partial<DevicePrefs>): void {
  const valid = Object.entries(patch).filter(([key, v]) => VALID[key as keyof DevicePrefs]?.(v));
  const next: DevicePrefs = { ...readDevicePrefs(), ...Object.fromEntries(valid) };
  cache = next;
  const changed = KEYS.filter((key) => next[key] !== DEFAULT_DEVICE_PREFS[key]);
  const raw = JSON.stringify(Object.fromEntries(changed.map((key) => [key, next[key]])));
  try {
    window.localStorage.setItem(DEVICE_PREFS_KEY, raw);
  } catch {
    // Storage is blocked: the choice lasts for this page only.
  }
  if (isLocalMode()) {
    try {
      document.cookie = `${DEVICE_PREFS_COOKIE}=${encodeURIComponent(raw)};path=/;max-age=${COOKIE_MAX_AGE};samesite=lax`;
    } catch {
      // No cookies: localStorage keeps the choice for this port.
    }
  }
  applyToPage(next);
  storeSoundForWorker();
  listeners.forEach((listener) => listener());
}

function onStorage(event: StorageEvent): void {
  if (event.key !== DEVICE_PREFS_KEY && event.key !== null) return;
  cache = null;
  applyToPage(readDevicePrefs());
  listeners.forEach((listener) => listener());
}

// Never removed: `cache` lives as long as the page, also while no component subscribes. With an
// old cache, the next save would erase the choices of another tab. Some node tests have a bare `window`.
if (typeof window !== "undefined") window.addEventListener?.("storage", onStorage);

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

/** The current choices; the component renders again when one changes. */
export function useDevicePrefs(): DevicePrefs {
  return useSyncExternalStore(subscribe, readDevicePrefs, () => DEFAULT_DEVICE_PREFS);
}
