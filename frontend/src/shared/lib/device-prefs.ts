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
  OWN_FONT,
  PANEL_MOTION,
  PANEL_MOTION_MAX,
  PREVIEW_WIDTHS,
  PROMPT_SIZE,
  PROMPT_SIZE_MAX,
  PROMPT_SIZE_MIN,
  UI_SIZE,
  UI_SIZE_MAX,
  UI_SIZE_MIN,
} from "./device-prefs-script";
import { isLocalMode } from "./runtime-env";

export {
  CHAT_SIZE_MAX,
  CHAT_SIZE_MIN,
  OWN_FONT,
  PANEL_MOTION,
  PANEL_MOTION_MAX,
  PROMPT_SIZE_MAX,
  PROMPT_SIZE_MIN,
  UI_SIZE_MAX,
  UI_SIZE_MIN,
};
/** The terminal's text size while neither it nor the code has a size of its own. */
export const TERMINAL_SIZE = 14;
export const TERMINAL_SIZE_MIN = 8;
export const TERMINAL_SIZE_MAX = 24;
export const DEFAULT_CHAT_SIZE = 14;
export const SCROLLBACK_LINES = [1000, 5000, 20000, 50000] as const;
const TEXT_MAX = 500;
/** The choices also go into a cookie of at most 4 KB. */
const HIDDEN_MODELS_MAX = 1000;

export type DictationSource = "" | "engine" | "openai" | "xai" | "openrouter" | "elevenlabs";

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
  /** The labels in the order of preference, one on each line. An empty line is the system's. */
  microphoneOrder: string;
  /** Attach a voice recording in place of its words when the model takes audio. */
  rawAudio: boolean;
  /** The language of offline dictation in the desktop app. Empty is the app's language. */
  dictationLanguage: string;
  /** Take "um" and other hesitation sounds out of the words of offline dictation. */
  removeHesitation: boolean;
  /** The text size of chat messages, in px. */
  chatSize: number;
  /** The font of the interface. Empty is the app's font for its language. */
  uiFont: string;
  /** The size of the interface's text, in px. Every size of the app follows it. */
  uiSize: number;
  /** The font of the message box. Empty is the interface's. */
  promptFont: string;
  promptSize: number;
  /** The font of the terminal. Empty is the code font. */
  terminalFont: string;
  /** The text size of the terminal, in px. 0 is the code size. */
  terminalSize: number;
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
  /** A link to a pull request opens it beside the chat, not on its web page. */
  pullLinksInApp: boolean;
  /** Where a click on a file link in a chat shows the file. */
  fileLinkTarget: "panel" | "dialog";
  /** Where a side chat or an agent's chat opens: beside the chat, or in its place. */
  sideChatTarget: "panel" | "main";
  /** The parts of a chat's Details tab, in order; a minus hides one. Empty is the default list. */
  chatDetails: string;
  /** A double-click on inline code selects the whole snippet, not one word. */
  selectInlineCode: boolean;
  /** How the chat's changes show a diff: one column, or old and new side by side. */
  diffLayout: "unified" | "split";
  /** The changes of a local chat open without the lines that differ only in white space. */
  diffHideSpace: boolean;
  /** Which files are open at first in the changes of a chat. "auto" closes the files after many lines. */
  diffFiles: "auto" | "open" | "closed";
  /** The colors of added and removed lines. Blue and orange also differ for people who see red and green alike. */
  diffHues: "red-green" | "blue-orange";
  /** The links of a local app in the sidebar. A hidden page stays in the search. */
  sidebarIssues: boolean;
  sidebarPullRequests: boolean;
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
  /** Tell when another computer asks to join the T3 Connect account. */
  joinNotices: boolean;
  /** The time (ms) until which these notices stay away. */
  joinNoticesMutedUntil: number;
  /** What the local chats may send about their use later. Nothing reads it to send: no receiver exists yet. */
  localUsageData: "off" | "minimal" | "full";
  /** Take a word or a phrase that comes twice in a row out of the words of offline dictation. */
  removeRepeats: boolean;
  /** Leave silence and background noise out of what offline dictation listens to. */
  skipSilence: boolean;
  /** Who writes dictated words: "" is the model that Skynet has, "engine" a model of the chat engine, else a company. */
  dictationSource: DictationSource;
  /** The OpenRouter model that writes dictated words. */
  dictationRouterModel: string;
  /** Dictated words come out in English. */
  dictationToEnglish: boolean;
  /** The word that the user says before a correction, or "". */
  dictationCorrectionWord: string;
  /** A text model corrects dictated words before they reach the draft. */
  dictationCleanUp: boolean;
  /** What the user asks of that model, or "" for the engine's own instructions. */
  dictationCleanUpInstructions: string;
  /** The dictation key: each press starts or stops, the key is held while speaking, or both by the length of the press. */
  dictationKeyMode: "auto" | "toggle" | "hold";
  /** Whether a bar of a usage limit fills with what is used, or empties with what is left. */
  usageLimitsAs: "used" | "left";
  /** The models that the token report leaves out: `provider/model`, one on each line. */
  usageHiddenModels: string;
  /** The reasoning effort in the composer: its name, or bars. */
  effortDisplay: "label" | "bars";
  /** How wide an HTML preview in a chat grows. The messages keep their own width. */
  htmlPreviewWidth: keyof typeof PREVIEW_WIDTHS;
  /** How long a panel takes to open or close, in ms. 0 is at once. */
  panelMotion: number;
  /** One panel width for every chat. Off keeps a width for each chat. */
  samePanelWidth: boolean;
  /** Thin gray text edges on a Mac. Off uses the edges of macOS. */
  fontSmoothing: boolean;
  /** The order of the chat groups in the sidebar. A drag of a group makes it "manual". */
  sidebarGroupOrder: "updated" | "created" | "manual";
  /** The details of a chat row in the sidebar, as `chat-row-layout.ts` writes them. Empty is the default row. */
  chatRowLayout: string;
  /** The message box shows Markdown as formatted text. Off shows the text as typed. */
  formattedDraft: boolean;
  /** Local chats: the "/" list also has the skills. The "$" list always has them. */
  skillsInSlashMenu: boolean;
  /** Local chats: the panel of a chat opens by itself for subagents, a pull request or many changes. */
  openPanels: boolean;
  /** Local chats: a short reply to finished background work folds once a newer reply replaced it. */
  foldBackgroundUpdates: boolean;
  /** Local chats: the message box keeps the project and the branch after the first message. */
  keepChatPlace: boolean;
}

export const DEFAULT_DEVICE_PREFS: DevicePrefs = {
  sendKey: "enter",
  followUp: "queue",
  suggestions: true,
  compactIdle: true,
  compactInBackground: false,
  microphone: "",
  microphoneOrder: "",
  rawAudio: false,
  dictationLanguage: "",
  removeHesitation: true,
  chatSize: DEFAULT_CHAT_SIZE,
  uiFont: "",
  uiSize: UI_SIZE,
  promptFont: "",
  promptSize: PROMPT_SIZE,
  terminalFont: "",
  terminalSize: 0,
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
  pullLinksInApp: true,
  fileLinkTarget: "panel",
  sideChatTarget: "panel",
  chatDetails: "",
  selectInlineCode: false,
  diffLayout: "unified",
  diffHideSpace: false,
  diffFiles: "auto",
  diffHues: "red-green",
  sidebarIssues: true,
  sidebarPullRequests: true,
  chatWidth: "comfortable",
  timeFormat: "locale",
  renderMath: true,
  openAtLastMessage: false,
  announcements: "status",
  statusInWindowTitle: false,
  contrast: 100,
  coverPrivate: false,
  joinNotices: true,
  joinNoticesMutedUntil: 0,
  localUsageData: "off",
  removeRepeats: false,
  skipSilence: true,
  dictationSource: "",
  dictationRouterModel: "",
  dictationToEnglish: false,
  dictationCorrectionWord: "",
  dictationCleanUp: false,
  dictationCleanUpInstructions: "",
  dictationKeyMode: "auto",
  usageLimitsAs: "used",
  usageHiddenModels: "",
  effortDisplay: "label",
  htmlPreviewWidth: "chat",
  panelMotion: PANEL_MOTION,
  samePanelWidth: true,
  fontSmoothing: true,
  sidebarGroupOrder: "manual",
  chatRowLayout: "",
  formattedDraft: true,
  skillsInSlashMenu: true,
  openPanels: false,
  foldBackgroundUpdates: false,
  keepChatPlace: false,
};

const COOKIE_MAX_AGE = 60 * 60 * 24 * 365;

const oneOf =
  (...allowed: readonly unknown[]) =>
  (value: unknown) =>
    allowed.includes(value);
const isFlag = (value: unknown) => typeof value === "boolean";
const inRange = (min: number, max: number) => (value: unknown) =>
  typeof value === "number" && value >= min && value <= max;
const isFont = (value: unknown) => typeof value === "string" && (value === "" || OWN_FONT.test(value));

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
  microphoneOrder: (v) => typeof v === "string" && v.length <= TEXT_MAX,
  rawAudio: isFlag,
  dictationLanguage: (v) => typeof v === "string" && /^([a-z]{2,3})?$/.test(v),
  removeHesitation: isFlag,
  chatSize: (v) => typeof v === "number" && v >= CHAT_SIZE_MIN && v <= CHAT_SIZE_MAX,
  uiFont: isFont,
  uiSize: inRange(UI_SIZE_MIN, UI_SIZE_MAX),
  promptFont: isFont,
  promptSize: inRange(PROMPT_SIZE_MIN, PROMPT_SIZE_MAX),
  terminalFont: isFont,
  terminalSize: (v) => v === 0 || inRange(TERMINAL_SIZE_MIN, TERMINAL_SIZE_MAX)(v),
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
  pullLinksInApp: isFlag,
  fileLinkTarget: oneOf("panel", "dialog"),
  sideChatTarget: oneOf("panel", "main"),
  chatDetails: (v) => typeof v === "string" && v.length <= TEXT_MAX && /^[a-zA-Z,-]*$/.test(v),
  selectInlineCode: isFlag,
  diffLayout: oneOf("unified", "split"),
  diffHideSpace: isFlag,
  diffFiles: oneOf("auto", "open", "closed"),
  diffHues: oneOf("red-green", "blue-orange"),
  sidebarIssues: isFlag,
  sidebarPullRequests: isFlag,
  chatWidth: oneOf(...Object.keys(CHAT_WIDTHS)),
  timeFormat: oneOf("locale", "12-hour", "24-hour"),
  renderMath: isFlag,
  openAtLastMessage: isFlag,
  announcements: oneOf("status", "messages", "everything"),
  statusInWindowTitle: isFlag,
  contrast: (v) => typeof v === "number" && v >= CONTRAST_MIN && v <= CONTRAST_MAX,
  coverPrivate: isFlag,
  joinNotices: isFlag,
  joinNoticesMutedUntil: inRange(0, Number.MAX_SAFE_INTEGER),
  localUsageData: oneOf("off", "minimal", "full"),
  removeRepeats: isFlag,
  skipSilence: isFlag,
  dictationSource: oneOf("", "engine", "openai", "xai", "openrouter", "elevenlabs"),
  dictationRouterModel: (v) => typeof v === "string" && v.length <= 160,
  dictationToEnglish: isFlag,
  dictationCorrectionWord: (v) => typeof v === "string" && v.length <= 50,
  dictationCleanUp: isFlag,
  dictationCleanUpInstructions: (v) => typeof v === "string" && v.length <= TEXT_MAX,
  dictationKeyMode: oneOf("auto", "toggle", "hold"),
  usageLimitsAs: oneOf("used", "left"),
  usageHiddenModels: (v) => typeof v === "string" && v.length <= HIDDEN_MODELS_MAX,
  effortDisplay: oneOf("label", "bars"),
  htmlPreviewWidth: oneOf(...Object.keys(PREVIEW_WIDTHS)),
  panelMotion: inRange(0, PANEL_MOTION_MAX),
  samePanelWidth: isFlag,
  fontSmoothing: isFlag,
  sidebarGroupOrder: oneOf("updated", "created", "manual"),
  chatRowLayout: (v) => typeof v === "string" && v.length <= TEXT_MAX && /^[a-z:,]*$/.test(v),
  formattedDraft: isFlag,
  skillsInSlashMenu: isFlag,
  openPanels: isFlag,
  foldBackgroundUpdates: isFlag,
  keepChatPlace: isFlag,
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

/** Set a CSS value of the user's own look, with the mark that turns its rule on; null takes both away. */
function applyOwn(name: "ui-font" | "prompt-font" | "prompt-size", value: string | null): void {
  const root = document.documentElement;
  root.toggleAttribute(`data-own-${name}`, value !== null);
  if (value === null) root.style.removeProperty(`--own-${name}`);
  else root.style.setProperty(`--own-${name}`, value);
}

/** Put the choices that CSS and `matchMedia` read on the page's root element. */
function applyToPage(prefs: DevicePrefs): void {
  const root = document.documentElement;
  if (prefs.chatSize === DEFAULT_CHAT_SIZE) root.style.removeProperty("--chat-font-size");
  else root.style.setProperty("--chat-font-size", `${prefs.chatSize / prefs.uiSize}rem`);
  // rem carries every size of the app, so the page's own size scales the whole interface.
  root.style.fontSize = prefs.uiSize === UI_SIZE ? "" : `${prefs.uiSize}px`;
  applyOwn("ui-font", prefs.uiFont ? JSON.stringify(prefs.uiFont) : null);
  applyOwn("prompt-font", prefs.promptFont ? JSON.stringify(prefs.promptFont) : null);
  applyOwn("prompt-size", prefs.promptSize === PROMPT_SIZE ? null : `${prefs.promptSize}px`);
  const width = CHAT_WIDTHS[prefs.chatWidth];
  if (width) root.style.setProperty("--chat-width", width);
  else root.style.removeProperty("--chat-width");
  const preview = PREVIEW_WIDTHS[prefs.htmlPreviewWidth];
  if (preview) root.style.setProperty("--preview-width", preview);
  else root.style.removeProperty("--preview-width");
  if (prefs.panelMotion === PANEL_MOTION) root.style.removeProperty("--panel-motion");
  else root.style.setProperty("--panel-motion", `${prefs.panelMotion}ms`);
  root.toggleAttribute("data-system-smoothing", !prefs.fontSmoothing);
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
