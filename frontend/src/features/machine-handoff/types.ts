import type { HandoffFailure } from "@/features/local-engine/types";

/** Why a computer cannot take the chat now. */
export type MachineBlock = "no_agent" | "busy" | HandoffFailure;

/** One of the user's own computers, linked in the settings. */
export interface Machine {
  id: string;
  name: string;
  block: MachineBlock | null;
  /** The repository is not there yet, so the move brings a copy of it. */
  needsRepository: boolean;
}

/** What goes with the chat. */
export interface HandoffContents {
  messages: number;
  /** Null for a chat with no repository. */
  code: {
    /** Null when no branch is checked out. */
    branch: string | null;
    /** Null when Git does not know it. */
    commitsNotPushed: number | null;
    filesNotCommitted: number;
  } | null;
}

/** Where the move of one chat is. Null: no move. */
export type Handoff =
  /** The agent still works. The chat moves when it ends its answer. */
  | { phase: "waiting"; machine: string }
  /** `measured` only when the app knows the size of what it sends. */
  | {
      phase: "moving";
      machine: string;
      startedAt: number;
      measured?: { done: number; total: number };
    }
  | { phase: "moved"; machine: string }
  | { phase: "failed"; machine: string; reason: string };
