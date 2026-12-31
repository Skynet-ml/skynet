/** The installed app's quit keys, menu bar, Dock number and questions. Its main process keeps the choices. */
import { isLocalMode } from "@/shared/lib/runtime-env";
import type { DesktopSettings, QuitShortcut } from "./types";

export type QuitHint =
  | { state: "down"; mode: Exclude<QuitShortcut, "direct"> }
  | { state: "up" };

interface BehaviourBridge {
  /** Null for a page that is not the app. */
  get: () => Promise<DesktopSettings | null>;
  save: (change: Partial<DesktopSettings>) => Promise<unknown>;
  onQuitHint: (listener: (hint: QuitHint) => void) => () => void;
}

/** Null on the web, in remote mode and in an older desktop app. */
export function behaviourBridge(): BehaviourBridge | null {
  if (typeof window === "undefined" || !isLocalMode()) return null;
  const { skynetDesktop } = window as { skynetDesktop?: { behaviour?: BehaviourBridge } };
  return skynetDesktop?.behaviour ?? null;
}

/** The saved choices. Throws when the app does not give them. */
export async function readBehaviour(): Promise<DesktopSettings> {
  const saved = await behaviourBridge()?.get();
  if (!saved) throw new Error("The desktop app did not give its choices.");
  return saved;
}

/** Ask before the app deletes a chat, unless the user turned the question off. Without the app it always asks. */
export function askBeforeDelete(ask: () => void, go: () => void): void {
  if (!behaviourBridge()) return ask();
  // Choices that cannot be read never remove the question.
  void readBehaviour().then((saved) => (saved.askBeforeDelete ? ask() : go()), ask);
}

/** The user can undo these two, so they ask only when the user turned the question on. */
function askIfOn(key: "askBeforeArchive" | "askBeforeUnpin", ask: () => void, go: () => void): void {
  if (!behaviourBridge()) return go();
  void readBehaviour().then((saved) => (saved[key] ? ask() : go()), go);
}

export const askBeforeArchive = (ask: () => void, go: () => void): void =>
  askIfOn("askBeforeArchive", ask, go);

export const askBeforeUnpin = (ask: () => void, go: () => void): void =>
  askIfOn("askBeforeUnpin", ask, go);
