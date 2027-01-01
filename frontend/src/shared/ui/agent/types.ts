import type { ChatStreamEvents } from "@/features/local-engine/chat-stream";
import type { NarrationPart } from "@/shared/lib/narration";
import type { ThinkingSegment } from "@/shared/lib/thinking-segments";
import type { MediaAttachment } from "./media-attachments";
import type { ModelParts } from "./model-parts";

/** What an agent on this computer asked for in the chat (a secret, a link to a computer, a move), or a chat that it started. */
export type AgentRequest = ChatStreamEvents["agent_request"];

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

export type StartStepId =
  "repository" | "setup" | "sandbox" | "agent" | "traffic" | "traffic_unknown";
export type StartStepState = "waiting" | "active" | "done" | "skipped" | "failed";

/** One step of the first start of a web chat's sandbox. */
export interface StartStep {
  id: StartStepId;
  state: StartStepState;
  /** The setup script really runs now, so this start is a slow one. */
  fresh?: boolean;
  /** The sandbox starts from the files that an earlier setup saved. */
  savedCopy?: boolean;
  /** Why the step failed; a setup script's output. */
  problem?: string;
  /** When this device saw the step begin (`Date.now()`); a replayed or saved step has none. */
  startedAt?: number;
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
  /** A user message sent into a running turn: it starts no turn of its own. */
  steer?: boolean;
  /** A user turn that a loop or a schedule started: the transcript labels it, and it is not the user's message. */
  scheduled?: { title: string };
  /** A user turn that the server refused for a scheduled run. It is the last message, and it goes before any later one. */
  unsent?: boolean;
  /** The saved message that an unsent edit replaces: its text, and how many earlier user messages have that text. */
  editOf?: { text: string; occurrence: number };
  /** Images, video and audio sent with a user turn; each id is the stored file's id. */
  media?: readonly MediaAttachment[];
  /** The models a user turn tags, as picked in the "@" menu. */
  modelTags?: readonly ModelTag[];
  /** The places in a user turn's `content` that the user did not write; no name in them acts. */
  modelParts?: ModelParts;
  /**
   * The turn's reasoning, one segment per stretch between tool calls or
   * prose, kept on the message so it streams live and earlier turns still show it.
   */
  thinkingSegments?: readonly ThinkingSegment[];
  /** What the agent said it would do this turn, shown above its activity. */
  plan?: string | null;
  /** How the start of the chat's sandbox goes. Only the chat's owner gets it from a saved chat. */
  startSteps?: readonly StartStep[];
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
  /** A local CLI's progress text in the turn; it is not the reply. */
  commentary?: string;
  /** The same progress text cut at the tool calls, so each part heads the steps after it. */
  narration?: readonly NarrationPart[];
  /** The local CLI's latest to-do list in the turn. */
  todos?: TodoList;
  /** The local CLI's retry, rate-limit and other notices in the turn, oldest first. */
  notices?: readonly ProviderNotice[];
  /** What the agent asked the user for in the turn, oldest first, each with its newest state. */
  requests?: readonly AgentRequest[];
  /** `plan` is a plan-mode turn's proposed plan, which the user can run. */
  proposedPlan?: boolean;
  /**
   * The mode a user message was sent in, only on this screen: `plan`, or either mode on a message
   * that the server refused. A retry after an error keeps it.
   */
  interactionMode?: "default" | "plan";
}

/** A model or CLI that a message tags, so the chat's agent gives it a part of the work. */
export interface ModelTag {
  /** The model id a request sends. */
  value: string;
  /** The model's name, with its CLI or key when it has one. */
  label: string;
  /** The reasoning effort the user chose; without it the chat's agent chooses. */
  effort?: string;
  /**
   * Where the tag stands in the message's Markdown text: the start and the end of each place. The
   * user's pick or typing makes it. Without it, as in an older message, the text shows no tag.
   */
  at?: ReadonlyArray<readonly [number, number]>;
}

/** One step of a local CLI's to-do list. */
export interface TodoStep {
  step: string;
  status: "pending" | "in_progress" | "completed";
  /** The text shown while the step runs (Claude's `activeForm`), for example "Running tests". */
  activeForm?: string;
}

/** A local CLI's whole to-do list; each update replaces the last one. */
export interface TodoList {
  explanation: string;
  steps: TodoStep[];
  /** The turn was stopped or failed, so its open steps stay on screen. */
  cutShort?: boolean;
}

/** A local CLI's notice in the turn, for example a retry or a rate limit. */
export interface ProviderNotice {
  level: "info" | "warning" | "error";
  kind: string;
  message: string;
  retryInS: number | null;
  /** The MCP server that the chat can sign in to. `requested`: the agent added it for the user. */
  mcpSignIn?: { chatId: string; providerThreadId: string; server: string; requested: boolean };
  /** Background work of the turns above woke the agent, so this turn continues their block. */
  wake?: true;
  /** When the notice arrived (ms); it places the notice among the turn's calls. */
  at?: number;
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

/** Who paid for a turn: Skynet credits, the user's own provider key, or a CLI's account. */
export interface TurnAccount {
  kind: "managed" | "own_key" | "cli";
  /** The key's provider, or the CLI's provider id. */
  provider?: string | null;
  /** The user's name for the key. */
  label?: string | null;
  /** The CLI account's id. A stored turn names the account only by it. */
  id?: string | null;
  /** The user's name for the CLI account, from an older version. */
  name?: string | null;
  /** Only in a live turn, or in one that an older version stored. */
  email?: string | null;
  plan?: string | null;
}

/** Token usage, cost and timing of one agent turn, as the backend measured it. */
export interface TurnStats {
  inputTokens: number | null;
  /** The part of `inputTokens` read from the prompt cache. */
  cachedInputTokens?: number | null;
  outputTokens: number | null;
  /** The part of `outputTokens` the model spent on reasoning. */
  reasoningTokens?: number | null;
  /** Output tokens of the reply alone, without side calls such as thinking labels. */
  replyOutputTokens?: number | null;
  /** Billed cost in US cents. */
  cents: number | null;
  /** What providers reported for calls on the user's own keys, in dollars. Skynet does not charge it. */
  ownKeyUsd?: number | null;
  /** A call reported no cost, so the known cost is only a part. Unset on a turn from before this field. */
  costPartial?: boolean;
  /** Null when the turn's payer is not known. */
  account?: TurnAccount | null;
  /** The reader is not the payer, so the backend left out the account and the cost. */
  private?: boolean;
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
  /** An HTML fragment that shows the option; drawn sanitized while the option has focus. */
  preview?: string;
  /** A CSS color for the label, as the chat's permission modes have. */
  hue?: string;
}

/** One question of an `ask_user` call: a short header, the question, and its answers. */
export interface AskedQuestion {
  question: string;
  /** Short chip label for the question's tab; empty for a result stored before SKY-1198. */
  header: string;
  options: QuestionChoice[];
  /** The user may pick several options. */
  multiSelect: boolean;
}

/** One answered question, as the transcript's answered card shows it. */
export interface AnsweredItem {
  question: string;
  /** The answer as sent: the picked labels, then the typed text, joined by ", ". */
  answer: string;
  /** The question's options, so the card shows them all with the picked ones marked. */
  options: QuestionChoice[];
  picks: string[];
  /** Text the user gave that is not an option; empty when unused. */
  other: string;
}

/** The user's answer to one asked question so far. */
export interface AskAnswer {
  /** Picked option labels. */
  picks: string[];
  /** Text typed in the question's "Other" row; empty when unused. */
  other: string;
  /** The places in `other` that the user did not write, such as text of a recalled message. */
  otherParts?: ModelParts;
}

// The answer picker's rules: pure, so ask-user.test.ts covers them without a DOM.

/** One empty answer for each question. */
export function emptyAnswers(count: number): AskAnswer[] {
  return Array.from({ length: count }, () => ({ picks: [], other: "" }));
}

/** The answer's values in the options' order, then the typed "Other" text. */
export function answerValues(question: AskedQuestion, answer: AskAnswer | undefined): string[] {
  if (!answer) return [];
  const picks = question.options.map((o) => o.label).filter((l) => answer.picks.includes(l));
  const other = answer.other.trim();
  return other ? [...picks, other] : picks;
}

/** Pick an option: a single-select question takes only it, a multi-select question toggles it. */
export function pickOption(question: AskedQuestion, answer: AskAnswer, label: string): AskAnswer {
  if (!question.multiSelect) return { picks: [label], other: "" };
  const picks = answer.picks.includes(label)
    ? answer.picks.filter((l) => l !== label)
    : [...answer.picks, label];
  return { ...answer, picks };
}

/** How many questions have no answer yet. */
export function unansweredCount(questions: readonly AskedQuestion[], answers: readonly AskAnswer[]): number {
  return questions.filter((q, i) => answerValues(q, answers[i]).length === 0).length;
}

/** Move `delta` questions, held inside the questions; the picker has no review step. */
export function moveStep(step: number, delta: number, questionCount: number): number {
  return Math.min(Math.max(step + delta, 0), questionCount - 1);
}

/**
 * The first unanswered question after `from`, wrapping around.
 *
 * Returns:
 *   Its index, or null when every question has an answer and the picker sends.
 */
export function nextUnanswered(
  questions: readonly AskedQuestion[],
  answers: readonly AskAnswer[],
  from: number,
): number | null {
  for (let k = 1; k <= questions.length; k++) {
    const index = (from + k) % questions.length;
    if (answerValues(questions[index]!, answers[index]).length === 0) return index;
  }
  return null;
}

/** The step move of a Left or Right arrow key; the arrows swap in a right-to-left layout. */
export function arrowStep(key: string, rtl: boolean): number {
  const forward = rtl ? "ArrowLeft" : "ArrowRight";
  const back = rtl ? "ArrowRight" : "ArrowLeft";
  return key === forward ? 1 : key === back ? -1 : 0;
}
