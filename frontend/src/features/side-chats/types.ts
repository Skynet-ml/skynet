import type { BackgroundState } from "@/shared/lib/subagent-transcript";
import type { AgentMessage } from "@/shared/ui/agent/types";

/** A chat that starts with the context of its parent chat and runs beside it. */
export interface SideChat {
  id: string;
  /** Null until the first message names it. */
  name: string | null;
  /** Null while it has no message. */
  state: BackgroundState | null;
  /** It waits for an answer or an approval of the user. */
  waiting?: boolean;
  /** The time of its last reply, or of the reply that runs now. */
  elapsedMs: number | null;
  /** What it does now, or the start of its last reply. */
  detail?: string | null;
  /** The chat of an agent. Its answer goes to the main chat without the user. */
  agent?: boolean;
  messages: AgentMessage[];
  load: "ready" | "loading" | "failed";
  /** Why its last message got no full reply. */
  error?: string | null;
  /** Null for the automatic choice. */
  model: string | null;
  effort: string | null;
}

export interface SideChatActions {
  /** Start a side chat of this chat, with its model and effort. */
  create: () => void;
  /** Send a message. A chat that works takes it into its running turn. */
  send: (id: string, message: string) => void;
  stop: (id: string) => void;
  /** A model of another CLI moves the chat to that CLI. */
  setModel: (id: string, model: string | null) => void;
  setEffort: (id: string, effort: string | null) => void;
  /** Put the result of the side chat into the main chat. */
  addToChat: (id: string) => void;
  /** Open the chat in the place of the main chat. */
  openInMain?: (id: string) => void;
  /** Read the chat again after a failed load. */
  reload: (id: string) => void;
}
