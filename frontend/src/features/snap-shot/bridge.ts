/** The desktop app's screen capture, and the one copy of its settings that the composer and Settings share. */
import { useSyncExternalStore } from "react";

import type { SnapShotSource } from "@/features/local-engine/types";
import { engineState, PROVIDERS_CHANGED_EVENT, readEngineState, watchEngineState } from "@/features/local-runtime";
import { isLocalMode } from "@/shared/lib/runtime-env";
import type {
  SnapConfigError,
  SnapConfigPreview,
  SnapConfigRequest,
  SnapConfigResult,
  SnapKeys,
  SnapSettings,
  SnapSetup,
  SnapSetupAction,
  SnapSource,
  SnapTarget,
} from "./types";

type Blocked = "no-permission" | "needs-restart";

/** What one capture gave. */
export type SnapShot =
  | {
      status: "taken";
      name: string;
      type: string;
      bytes: Uint8Array<ArrayBuffer>;
      source?: SnapShotSource;
      /** The picture waits on the screen for the place of its tile. */
      flies?: true;
    }
  /** `shortcut-failed`: the keys do not work, so no press takes a picture. `needs-setup`: a Linux desktop needs the step in Settings first. */
  | { status: "cancelled" | "failed" | "shortcut-failed" | "needs-setup" | Blocked };

export interface SnapState {
  settings: SnapSettings;
  permission: "ready" | Blocked;
  /** macOS lets the app read the text of other apps. */
  textAllowed?: boolean;
  /** False where the user cannot draw an area (Windows). */
  area?: boolean;
  /** Missing where the desktop needs no step. */
  setup?: SnapSetup | null;
  /** The shortcut of a Linux desktop; missing on other systems. */
  keys?: SnapKeys | null;
}

interface CaptureBridge {
  state: () => Promise<SnapState>;
  windows: () => Promise<Exclude<SnapSource, { status: "loading" }>>;
  take: (target: SnapTarget) => Promise<SnapShot>;
  save: (change: Partial<SnapSettings>) => Promise<{ ok: boolean; settings: SnapSettings }>;
  listen: (on: boolean) => Promise<void>;
  openPermission: () => Promise<void>;
  openTextPermission?: () => Promise<void>;
  /** The tile of the last picture, in page pixels; null when it has none. */
  land?: (place: { x: number; y: number; width: number; height: number } | null) => Promise<void>;
  setup?: (action?: SnapSetupAction) => Promise<SnapSetup | null>;
  shortcut?: () => Promise<SnapKeys | null>;
  retryShortcut?: () => Promise<void>;
  /** Null when the user chose no file. */
  previewShortcut?: (request: SnapConfigRequest) => Promise<SnapConfigPreview | SnapConfigError | null>;
  applyShortcut?: (id: string) => Promise<SnapConfigResult | SnapConfigError>;
  onShortcutChanged?: (listener: () => void) => () => void;
  restart: () => Promise<void>;
  onShot: (listener: (shot: SnapShot) => void) => () => void;
}

/** The capture of the Mac or Windows app; null on the web, in remote mode and in an older desktop app. */
export function captureBridge(): CaptureBridge | null {
  if (typeof window === "undefined" || !isLocalMode()) return null;
  return (window as { skynetDesktop?: { capture?: CaptureBridge } }).skynetDesktop?.capture ?? null;
}

const listeners = new Set<() => void>();
let state: SnapState | null = null;

function publish(next: SnapState | null): void {
  state = next;
  for (const listener of [...listeners]) listener();
}

let setupAsked = 0;
let setupActions = 0;

/** Ask the desktop for its step, after the action if there is one. Only the newest answer counts. */
async function askSetup(action?: SnapSetupAction): Promise<void> {
  // A running action gives the newer state at its end.
  if (!action && setupActions > 0) return;
  const asked = ++setupAsked;
  const setup = await captureBridge()?.setup?.(action);
  if (asked === setupAsked && state) publish({ ...state, setup });
}

let keysAsked = 0;

/** Ask for the shortcut of a Linux desktop. Only the newest answer counts. */
async function askKeys(): Promise<void> {
  const asked = ++keysAsked;
  const keys = await captureBridge()?.shortcut?.();
  if (asked === keysAsked && state) publish({ ...state, keys });
}

/** Do the step that the user chose. An error means that the desktop did not do it. */
export async function changeSnapSetup(action: SnapSetupAction): Promise<void> {
  setupActions++;
  try {
    await askSetup(action).finally(() => setupActions--);
  } catch (error) {
    await askSetup().catch(() => {});
    throw error;
  }
}

let settingsSaved = 0;

/** Read the settings and the macOS permission again. They stay null while the chat engine is off. */
async function loadSnapState(): Promise<void> {
  const bridge = captureBridge();
  if (!bridge) return publish(null);
  try {
    const engine = await readEngineState();
    // The feature stays as it was: hidden before the first answer. The event brings the next read.
    if (!engine) return;
    // Asked last, so that a slow engine answer cannot bring old settings back.
    if (engine === "off") return publish(null);
    const saved = settingsSaved;
    const next = await bridge.state();
    // Another part of the page can read "off" before the app answers.
    if (engineState() === "off") return publish(null);
    // The answer can be older than a change that the user saved while it was open.
    const settings = saved === settingsSaved ? next.settings : (state?.settings ?? next.settings);
    publish({ ...next, settings, setup: state?.setup, keys: state?.keys });
    await Promise.all([askSetup(), askKeys()]);
  } catch {
    // The app did not answer: the feature stays as it was.
  }
}

const refresh = () => void loadSnapState();
let stopKeys: (() => void) | undefined;
// No event tells that the engine is off, so a read of another part of the page must hide the capture.
const hideWhenOff = () => void (engineState() === "off" && publish(null));
let unwatch = () => {};

function subscribe(listener: () => void): () => void {
  // The permission changes in System Settings, so each return to the app reads it again.
  if (listeners.size === 0) {
    window.addEventListener("focus", refresh);
    stopKeys = captureBridge()?.onShortcutChanged?.(() => void askKeys().catch(() => {}));
    window.addEventListener(PROVIDERS_CHANGED_EVENT, refresh);
    unwatch = watchEngineState(hideWhenOff);
  }
  listeners.add(listener);
  refresh();
  return () => {
    listeners.delete(listener);
    if (listeners.size > 0) return;
    window.removeEventListener("focus", refresh);
    stopKeys?.();
    window.removeEventListener(PROVIDERS_CHANGED_EVENT, refresh);
    unwatch();
  };
}

/** The settings and the permission; null where the feature does not exist. */
export function useSnapState(): SnapState | null {
  return useSyncExternalStore(
    subscribe,
    () => state,
    () => null,
  );
}

/** Save a change. False when the keys do not work: the old settings then stay. */
export async function saveSnapSettings(change: Partial<SnapSettings>): Promise<boolean> {
  const bridge = captureBridge();
  if (!bridge) return false;
  const { ok, settings } = await bridge.save(change);
  settingsSaved++;
  if (state) publish({ ...state, settings });
  return ok;
}

let receiving = false;
let paused = false;
const listen = () => void captureBridge()?.listen(receiving && !paused).catch(() => {});

/** Get the pictures of the shortcut. The keys work only until the returned call. */
export function receiveShots(listener: (shot: SnapShot) => void): () => void {
  const stop = captureBridge()?.onShot(listener);
  receiving = true;
  listen();
  return () => {
    stop?.();
    receiving = false;
    listen();
  };
}

/** Let go of the keys while the user records new ones, so that a press takes no picture. */
export function pauseShortcut(on: boolean): void {
  if (paused === on) return;
  paused = on;
  listen();
}
