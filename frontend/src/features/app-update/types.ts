import type { UpdateProgress } from "@/shared/layout/update-button";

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
