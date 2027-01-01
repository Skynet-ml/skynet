/** How much of the update has arrived. `total` is null when the server sends no size. */
export type UpdateProgress = { received: number; total: number | null; secondsLeft: number | null };

export type UpdateStep = "check" | "download" | "install";
export type UpdateChannel = "stable" | "preview";

/** What the app knows about its own update. The chat service inside the app has the same version. */
export type UpdateState =
  | { kind: "current" }
  | { kind: "checking" }
  | { kind: "available"; version: string }
  | { kind: "downloading"; version: string; progress: UpdateProgress | null }
  | { kind: "ready"; version: string }
  | { kind: "installing"; version: string }
  | { kind: "failed"; version: string | null; step: UpdateStep };

/** A chat on this computer that a restart interrupts. */
export interface OpenChat {
  id: string;
  title: string;
  /** `works`: the agent runs now. `waits`: the agent asked for an answer. */
  state: "works" | "waits";
}

export interface UpdateActions {
  check: () => void;
  download: () => void;
  /** Stops the open chats, installs the update and opens the app again. */
  restart: () => void;
}

/** What the desktop app sends about its update. The same shape as in `desktop/src/main/update-state.ts`. */
export interface UpdateSnapshot {
  state: UpdateState;
  /** The version that runs now. */
  version: string;
  /** When the last successful check ended, in milliseconds. */
  checkedAt: number | null;
  /** The versions that the app looks for. Null hides the choice. */
  channel: UpdateChannel | null;
  /** What the found version changes, one line each. */
  notes: string[];
  /** The organization whose policy turns the updates off. */
  managedBy?: string;
  /** The organization whose policy turns only the preview versions off. */
  previewOffBy?: string;
  /** The version of the chosen channel that the app must not install, because of its database. */
  switchBlock?: { version: string; reason: "database" | "unknown" };
}
