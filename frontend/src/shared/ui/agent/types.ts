import type { ThinkingSegment } from "@/shared/lib/thinking-segments";
import type { MediaAttachment } from "./media-attachments";

export type AgentStatus = "idle" | "streaming" | "queued" | "done" | "error";

type AgentToolStatus = "running" | "done" | "error";

export interface AgentToolCall {
  id: string;
  tool: string;
  reason: string;
  status: AgentToolStatus;
  startedAt: number;
  endedAt: number | null;
  payload?: Record<string, unknown>;
  /**
   * A card's own work still runs after the call returned (the coding tool
   * writes and checks code after the chat turn ended), so its turn's header
   * keeps counting. Set only for display, never stored.
   */
  working?: boolean;
  /** The auto-review stopped this call before it ran (SKY-706); the turn's header counts it. */
  autoReviewDenied?: boolean;
  /** The user declined this call at the approval prompt, so it never ran. */
  userDeclined?: boolean;
}

export interface AgentMessage {
  role: "assistant" | "user";
  content: string;
  toolCalls?: AgentToolCall[];
  model?: string | null;
  /** Concrete model the Auto Router picked for this turn, when resolved. */
  servedModel?: string | null;
  stats?: TurnStats | null;
  /** A user turn the app sent on the user's behalf: the transcript shows no bubble for it. */
  hidden?: boolean;
  /** Images, video and audio sent with a user turn; each id is the stored file's id. */
  media?: readonly MediaAttachment[];
  /**
   * The turn's reasoning, one segment per stretch between tool calls or
   * prose, kept on the message so it streams live and earlier turns still show it.
   */
  thinkingSegments?: readonly ThinkingSegment[];
  /** What the agent said it would do this turn, shown above its activity. */
  plan?: string | null;
  /** When the message was sent, in epoch ms. Older saved messages have none. */
  createdAt?: number;
  /**
   * Set on the first user message a compaction kept: the agent gets this
   * summary in place of every message before it.
   */
  compaction?: ChatCompaction;
  /** The saved message id, once the backend reports it. */
  id?: number;
  /** US cents of summary calls that stored no compaction, counted on this message. */
  sideCents?: number;
}

/** One condensing of a chat's older messages into a summary, as the backend reported it. */
export interface ChatCompaction {
  summary: string;
  reason: "threshold" | "manual";
  summarizedTurns: number;
  keptTurns: number;
  tokensBefore: number;
  tokensAfter: number;
  /** Billed cost of the summary call in US cents; null when the model reported no usage. */
  cents: number | null;
  createdAt: string;
}

/** Token usage, cost and timing of one agent turn, as the backend measured it. */
export interface TurnStats {
  inputTokens: number | null;
  outputTokens: number | null;
  /** Output tokens of the reply alone, without side calls such as thinking labels. */
  replyOutputTokens?: number | null;
  /** Billed cost in US cents. */
  cents: number | null;
  /** The part of `cents` that the turn's chat compaction took. */
  compactionCents?: number | null;
  durationMs: number | null;
  /** Time to the first reply token. */
  ttftMs: number | null;
  /** When the final answer (the reply text after the last tool call) started, in epoch ms. */
  finalAnswerAt?: number | null;
}

export interface AgentThinking {
  reasoning: string;
  /** One line on what this stretch of thinking worked out. */
  summary?: string;
  startedAt: number | null;
  endedAt: number | null;
  streaming: boolean;
}

/**
 * One pickable answer offered for a closed interview question — the Claude
 * Code / Codex-style multiple-choice option. The picker always adds its own
 * free-text path, so a `QuestionChoice` never represents "other".
 */
export interface QuestionChoice {
  label: string;
  /** One-line elaboration of what picking this answer means; may be empty. */
  description: string;
}
