"use client";

import * as React from "react";
import { toast } from "react-toastify";
import {
  hostCliCapabilities,
  hostCliChatModes,
  hostCliTurnModel,
  isHostCliModelId,
  localAgentEffort,
  localAgentModel,
  ModelNotSentError,
  localModelRefusalMessage,
  noteTurnRefusal,
  pickedCliAccount,
  type TurnLists,
  useLocalStatus,
} from "@/features/local-runtime";
import { browserTimeZone } from "@/shared/lib/schedule-rule";
import { composerSeed, readPref, rememberComposerPick } from "@/features/settings";
import { listBackgroundShells, worksInBackground } from "@/features/artifacts/tabs/subagents-tab";
import { formatMsg, msg } from "@/shared/lib/messages";
import type { WaitingRequest } from "@/shared/hooks/use-completion-notification";
import { I18N_KEY, tI18n } from "@/shared/lib/i18n";
import { knownErrorCodeMessage } from "@/shared/lib/user-error";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { readDevicePrefs } from "@/shared/lib/device-prefs";
import { webPicked } from "@/shared/lib/api";
import { parseSourceKey, sourceKey, type ApiSource } from "@/shared/lib/api-route";
import { supportedChatMode } from "@/shared/lib/chat-mode";
import { seedEffort, sentFastMode } from "@/shared/lib/effort-slider";
import { isSavedKeyPick } from "@/shared/lib/model-catalog";
import { modelHasServiceTier, readOptionPicks, turnModelOptions } from "@/shared/lib/model-options";
import {
  appendReasoning,
  closeThinking,
  lastEventAt,
  reopenThinking,
  startThinking,
  summarizeThinking,
  type ThinkingSegment,
} from "@/shared/lib/thinking-segments";
import { appendNarration } from "@/shared/lib/narration";
import { isTodoTool } from "@/shared/lib/todo-tools";

import type { AgentMessage, AgentStatus, AgentToolCall, ModelTag } from "@/shared/ui/agent/types";
import { moveTags, tagsAfter } from "@/shared/ui/agent/model-tags";
import type { ContextReport } from "@/shared/ui/agent/context-usage";
import { keptOriginals } from "@/shared/ui/agent/file-originals";
import {
  NO_PARTS,
  asMessage,
  asWritten,
  changed,
  partsToWire,
  type Message,
  type ModelParts,
} from "@/shared/ui/agent/model-parts";
import { joinPastes, splitPastes } from "@/shared/ui/agent/pasted-text";
import { withApprovalResolved, withAutoReviewDenied } from "@/shared/ui/agent/denied-count";
import { parseTurnStats } from "@/shared/ui/agent/turn-stats";
import { CAPACITY_ERROR_CODE, PROVIDER_QUOTA_ERROR_CODE } from "@/shared/ui/agent/capacity-retry";
import {
  midTurnOf,
  SteerQueue,
  type MidTurnQueue,
  type PendingMessage,
  type QueuedTurn,
} from "@/shared/ui/agent/steer-queue";
import { agentSteerChannel, newSteerKey } from "@/shared/ui/agent/use-steer-queue";

import {
  confirmGeneralistApproval,
  prewarmHostCli,
  streamCompaction,
  streamGeneralistAgent,
  stopCliSubagent,
  stopTurn,
  submitUserInput,
  type GeneralistAgentRequest,
  type ReconnectProgress,
  type SavedTimes,
  type SteerApplied,
} from "../lib/stream";
import {
  chatWindow,
  compactionAnchor,
  parseCompaction,
  withCompaction,
  withServerCost,
  withSideCents,
} from "../lib/compaction";
import { deleteChatMedia } from "../lib/chat-media";
import { endComputerChat, endComputerTurn, startComputerTurn } from "../lib/computer-state";
import { withBackgroundEnd, withSubagentWaiting } from "../lib/background-end";
import { followToolCards, isToolCard } from "../lib/engine-tool-cards";
import { engineSteerChannel, isEngineTurn, onEngine } from "../lib/engine-turns";
import { liveContextReport } from "../lib/live-context";
import { loadConversation, type ConversationDetail } from "../lib/conversation-api";
import { noteTools } from "../lib/known-tools";
import { noticeWords } from "../lib/notice-words";
import { rawExtras, rawWorkspace, workspaceFolder, type ChatWorkspace } from "../lib/chat-workspace";
import { settledWorkspace } from "./use-worktree-setup";
import {
  CHAT_DELETED,
  CONNECTION_LOST,
  dropPendingToolCalls,
  endSteeredCalls,
  endToolCalls,
  errorCause,
  isOpenCall,
  pendingToolCall,
  placeToolCall,
  settleToolCalls,
  shiftPastDropped,
} from "../lib/pending-tool-calls";
import { editMode, editTarget, retryMode, rollbackRefused } from "../lib/edit-turn";
import { askedQuestions } from "../lib/ask-user";
import { carriesPicks, lateAnswerMessage } from "../lib/user-input";
import { BACKGROUND_WAKE, hideKickoffs } from "../lib/screen-agent";
import { withStarts } from "../lib/start-steps";
import { noteRunningTurn, runningTurn, withRequest } from "../lib/stream-events";
import type {
  ApprovalChoice,
  ChatMode,
  ChatTurn,
  AccountSwitched,
  GoalUpdate,
  InteractionMode,
  PendingApprovalPayload,
  ProviderNotice,
  ToolEndPayload,
  ToolStartPayload,
  UserInputQuestion,
  UserInputRequestPayload,
  WizardState,
} from "../lib/types";
import { addTranscriptChunk, listSubagents, transcriptOf } from "../lib/subagent-calls";
import { cutTodos } from "../lib/todo-view";

/** Where a stream event came from, relative to what the panel is showing. */
export interface SessionEventContext {
  /** True when the event's session is the one currently displayed. */
  isActive: boolean;
  /** The session's local key, which stays when the chat gets its id. */
  sessionKey: string;
  /** The session's conversation id at event time (null before meta arrives). */
  conversationId: string | null;
}

/** What an edited message sends with its text, in place of what it had. */
export type EditOptions = Pick<AgentMessage, "media"> & { override?: WizardState };

/** A chat's saved messages and the server's saved time that belongs to them. */
export interface SavedMessages {
  messages: AgentMessage[];
  updatedAt: string;
  keyPick?: string | null;
  goal?: GoalUpdate | null;
}

export interface GeneralistAgentState {
  status: AgentStatus;
  statusLabel: string;
  messages: AgentMessage[];
  error: string | null;
  /** Machine code of the error, e.g. the balance gate's, so the panel can offer its way out. */
  errorCode: string | null;
  /**
   * Capacity errors in a row, this one included, that the chat may retry by
   * itself. A reply that ends with ``done``, another error, or a capacity error
   * after a tool call resets it to 0.
   */
  capacityFailures: number;
  /** The stream's reconnect attempt while it cannot connect, else null. */
  reconnect: ReconnectProgress | null;
  /** The approvals that wait for the user, oldest first; each is answered on its own. */
  pendingApprovals: PendingApprovalPayload[];
  /** A local CLI's questions that wait for the user's answers, oldest first. */
  pendingInputs: UserInputRequestPayload[];
  /** Questions the CLI no longer waits for; an answer goes to the agent as the next message. */
  lateInputs: UserInputRequestPayload[];
  /** Closes the late questions, as a mid-turn message carries their answers. */
  closeLateInputs: () => void;
  /** The chat's latest `context_usage` report (total, window, rows), or null. */
  contextUsage: ContextReport | null;
  /**
   * The chip's pick when this chat's last turn started: "" for a turn with no pick, which runs the
   * first model row, and null before the chat's first turn.
   */
  turnModel: string | null;
  /** Prompts the local CLI suggests for the next turn. */
  promptSuggestions: string[];
  /** The Codex goal of this chat, or null. */
  goal: GoalUpdate | null;
  conversationId: string | null;
  /** The open chat's local key. A new chat keeps it when it gets its id. */
  sessionKey: string;
  /** LiteLLM id of the composer menu's chosen model; null runs the default. */
  model: string | null;
  setModel: (model: string | null) => void;
  /** Reasoning-effort level for the chosen model; null runs its default. */
  reasoningEffort: string | null;
  setReasoningEffort: (effort: string | null) => void;
  /** Fast mode for the next turns on a local CLI model that takes it. */
  fastMode: boolean;
  setFastMode: (on: boolean) => void;
  /** Ultrafast tier for the next turns on an OpenRouter model that has it. */
  ultrafastMode: boolean;
  setUltrafastMode: (on: boolean) => void;
  /** Plan mode for the displayed chat's next turns, on a local CLI model with `plan_mode`. */
  interactionMode: InteractionMode;
  setInteractionMode: (mode: InteractionMode) => void;
  /** The CLI account the user picked in the displayed chat, by CLI provider; the next message uses it. */
  cliAccounts: Readonly<Record<string, string>>;
  setCliAccount: (provider: string, account: string) => void;
  /** Answer the local CLI's question request `requestId`; `attachments` holds stored file ids by question id. */
  answerInput: (
    requestId: string,
    answers: Record<string, Message[]>,
    attachments?: Record<string, string[]>,
  ) => Promise<boolean>;
  /** Send a chat turn; ``hidden`` sends it without a user bubble (a kickoff the app started).
   *  ``compactFirst`` runs the CLI's ``/compact`` first, and the message waits in the queue behind it.
   *  Returns false when the chat refuses the turn and the caller keeps its draft. */
  send: (
    message: Message,
    wizardStateOverride?: WizardState,
    options?: { hidden?: boolean; compactFirst?: boolean } & Pick<AgentMessage, "media" | "modelTags">,
  ) => boolean;
  /** The displayed chat's messages sent mid-turn: steered into the running
   *  turn or queued to run after it. */
  midTurn: MidTurnQueue;
  /** Returns false when the edit was refused; the editor then stays open. `modelTags` are the
   *  models that `content` tags, with their places in it. With `options` the edit sends their
   *  files. Without, it keeps the message's files. */
  editAndResend: (
    messageIndex: number,
    content: Message,
    modelTags?: readonly ModelTag[],
    options?: EditOptions,
  ) => boolean | void;
  /**
   * Take the message at `messageIndex` and all after it out of a chat, after the server took them out.
   * The chat can be off screen, or open again in another session than `chat.sessionKey`. A refused
   * message after them waits in the queue.
   */
  cutMessages: (
    chat: { sessionKey: string; conversationId: string | null },
    messageIndex: number,
  ) => void;
  /** Send the last user message again; `automatic` when the countdown does it, not the user.
   *  `compose` adds the picks of late questions to it. */
  retry: (automatic?: boolean, compose?: (message: Message) => Message) => void;
  stop: () => void;
  /** Answer the pending approval `callId`; `choice` carries the chat scope or a decline note. */
  confirmApproval: (callId: string, approved: boolean, choice?: ApprovalChoice) => Promise<void>;
  /** T3 Code's "Cancel turn" answer: decline the approval `callId`, then stop the turn. */
  cancelApproval: (callId: string) => Promise<void>;
  /**
   * Stop the running subagent call `callId` of a local CLI that declares
   * `stop_subagent`, or of a Skynet Pi chat; the turn goes on. When the CLI does not stop it, the turn stops.
   */
  stopSubagent: (callId: string) => Promise<void>;
  /** Stop every running subagent of the turn on screen, all at once; the turn goes on. */
  stopAllSubagents: () => Promise<void>;
  /** Start a fresh empty chat; every other chat keeps streaming untouched. */
  newSession: () => void;
  /** Show a chat that has no id yet, by session key. False when it is gone. */
  showSession: (key: string) => boolean;
  /** The session keys of the chats off screen whose first turn failed before they got an id. */
  lostStarts: string[];
  /**
   * Switch to the live session already holding this conversation, if one
   * exists (streaming, queued, or finished-but-kept). Returns false when the
   * conversation has no in-memory session and must be loaded from the server.
   */
  activateConversation: (id: string) => boolean;
  /**
   * Open a conversation as the displayed session. A null id shows messages
   * the server has no copy of: the next turn saves a new conversation.
   * `cliAccounts` are the account picks the session starts with.
   */
  openConversation: (id: string | null, messages: AgentMessage[], options?: OpenOptions) => void;
  /**
   * Show the saved messages that `read` returns in the live session of this conversation, which
   * keeps its goal, queue, context use and Stop state. Resolves false when the chat did not
   * take them: the read failed, a turn runs, or a failed turn or an unsaved edit waits for the user.
   */
  reloadConversation: (id: string, read: () => Promise<SavedMessages | null>) => Promise<boolean>;
  /** The server's saved time of the messages on view; null when the tab does not know it. */
  savedAt: string | null;
  /** Drop a conversation's session (aborting its stream) after deletion. */
  discardConversation: (id: string) => void;
  /** Drop a conversation's session that another window shows now; its turn goes on. */
  leaveConversation: (id: string) => void;
  /** Drop the displayed session (aborting its stream), even one with no server id yet. */
  discardActive: () => void;
  /** Conversation ids with a stream running or waiting in the queue. */
  busyConversationIds: ReadonlySet<string>;
  /** Conversation ids that wait for the user: an approval, or a question after the turn ends. */
  waitingConversationIds: ReadonlySet<string>;
  /** Busy sessions other than the displayed one (badge / pill signal). */
  backgroundBusyCount: number;
  /** The approvals and the questions that running chats wait for, of every chat in this window. */
  waitingRequests: WaitingRequest[];
  /** The displayed chat's compaction in progress, or null. */
  compacting: ChatCompacting | null;
  /** Condense the displayed chat's older messages now (`/compact`). */
  compact: (instructions: string) => void;
  /** Read the displayed chat's saved costs again, for `/session`. */
  syncCost: () => void;
}

/** A compaction in progress: started by the context threshold, or by `/compact`. */
export interface ChatCompacting {
  reason: "threshold" | "manual";
  /** How many window turns the summary reads; null until the server says. */
  summarizedTurns?: number | null;
  /** When the compaction started (ms epoch), so its row keeps its time across a remount. */
  startedAt: number;
}

export interface UseGeneralistAgentArgs {
  wizardState: WizardState;
  trustMode: ChatMode;
  /** The repository or folder a new chat's first turn binds it to. */
  workspace?: ChatWorkspace | null;
  /** The environment a new web chat runs in; null for the default one. */
  environmentId?: string | null;
  /** The MCP switches of a chat that the local engine does not have yet. */
  mcpServers?: React.RefObject<Readonly<Record<string, boolean>>>;
  /** Whether the local engine's account of the open chat can go back to an earlier message. Unset when it does not say. */
  rollsBack?: React.RefObject<boolean | undefined>;
  /** A chat beside the open one: its picks do not become the picks of a new chat. */
  side?: boolean;
  onToolStart?: (ev: ToolStartPayload, ctx: SessionEventContext) => void;
  onToolEnd?: (ev: ToolEndPayload, ctx: SessionEventContext) => void;
  onConversationMeta?: (id: string, title: string, ctx: SessionEventContext, updatedAt?: string) => void;
  /** The server ran a turn of this chat by itself just before this one. */
  onAfterWake?: (id: string) => void;
  /** A model title for a new chat. It never settles the turn. */
  onConversationTitle?: (id: string, title: string, cutTitle: string) => void;
  /** A new chat's stream closed before its model title came; the server may still save one. */
  onConversationTitleMissed?: (id: string, cutTitle: string) => void;
  /**
   * A turn of any chat starts on that chat's side with the composer's pick. The
   * returned function gets the turn's error code, or null when it ended well; a
   * turn that the user stops never calls it.
   */
  onTurnStart?: (source: ApiSource, model: string | null) => (code: string | null) => void;
  /** A chat's CLI account had no quota left, so its turn runs on another account. */
  onAccountSwitched?: (ev: AccountSwitched) => void;
}

// MCP tool names that mutate the user's optimization set. When one of these
// completes successfully inside the generalist agent, dispatch the same
// window event that manual UI flows (DeleteJobDialog, bulk delete, etc.) fire,
// so the sidebar and dashboard refresh without a page reload.
const OPTIMIZATION_MUTATING_TOOLS: ReadonlySet<string> = new Set([
  "delete_job_optimizations",
  "bulk_delete_jobs_optimizations_bulk_delete_post",
  "cancel_job_optimizations",
  "bulk_cancel_jobs_optimizations_bulk_cancel_post",
  "submit_unified_run_optimize_post",
  "rename_job_optimizations",
  "toggle_pin_job_optimizations",
  "clone_job_optimizations",
  "retry_job_optimizations",
  "bulk_pin_jobs_optimizations_bulk_pin_post",
  "pause_job_optimizations",
  "resume_job_optimizations",
  "restart_job_optimizations",
]);

// Submit tools whose success consumes the staged dataset + readiness. After
// one fires we drop the sticky wizard overlay so the next turn starts clean
// rather than re-carrying the just-submitted run's dataset id and flags.
const SUBMIT_TOOLS: ReadonlySet<string> = new Set(["submit_unified_run_optimize_post"]);

// SSE streams hold one HTTP connection each for their whole lifetime. Over
// HTTP/1.1 the browser allows six connections per origin, so an uncapped
// fan-out would starve every other API call to the backend. Runs beyond the
// cap wait in a FIFO queue and start automatically as slots free up.
const MAX_PARALLEL_STREAMS = 4;

type ModelPick = { model: string | null; effort: string | null };

// The abort reason of a turn that the user stopped or replaced. Every other abort only leaves the turn.
const USER_STOP = new DOMException("The user stopped the turn.", "AbortError");
// A stopped turn's connection closes after this time even when the server did not answer the stop.
const STOP_WAIT_MS = 2_000;

// The first session's key; ``keyCounterRef`` therefore starts at 1.
const INITIAL_SESSION_KEY = "session-0";

interface OpenOptions {
  moveQueue?: boolean;
  cliAccounts?: Record<string, string>;
  savedAt?: string;
  keyPick?: string | null;
  goal?: GoalUpdate | null;
}

/** Per-session render state — everything the panel needs to draw one chat. */
interface SessionView {
  key: string;
  conversationId: string | null;
  /** See ``GeneralistAgentState.savedAt``. */
  savedAt: string | null;
  /** The saved-key model that this person's last turn here ran on, or null. */
  keyPick: string | null;
  status: AgentStatus;
  statusLabel: string;
  messages: AgentMessage[];
  error: string | null;
  /** Machine code of the error, e.g. the balance gate's, so the panel can offer its way out. */
  errorCode: string | null;
  capacityFailures: number;
  reconnect: ReconnectProgress | null;
  pendingApprovals: PendingApprovalPayload[];
  inputs: InputEntry[];
  contextUsage: ContextReport | null;
  /** The chip's model when the turn that reported ``contextUsage`` started. */
  contextUsageModel: string | null;
  /** The chip's pick when the chat's last turn started; "" for a turn with no pick. */
  turnModel: string | null;
  promptSuggestions: string[];
  goal: GoalUpdate | null;
  compacting: ChatCompacting | null;
  /** Plan mode for the chat's next turns. */
  interactionMode: InteractionMode;
  /** The picked CLI account by provider. The server keeps the one that ran; this is the user's newer choice. */
  cliAccounts: Record<string, string>;
}

/** A turn captured at send time, replayed verbatim when a slot frees up. */
interface PendingRun {
  /**
   * Names this message to the server, which starts one turn for it. It is the turn's steer key too: for a
   * joined turn `turn:<id>`, which the server takes from the chat's owner.
   */
  clientTurnId: string;
  /** The model and effort at the send. A wait for a free stream must not change who pays. */
  pick: ModelPick;
  message: string;
  chatHistory: ChatTurn[];
  /** The message index of each `chatHistory` turn, for the compaction's anchor. */
  historyIndices: number[];
  /** The summary of the messages before `chatHistory`, from the latest compaction. */
  compactionSummary: string | null;
  /** The index of this turn's user message. */
  userIndex: number;
  wizardState: WizardState;
  trustMode: ChatMode;
  interactionMode: InteractionMode;
  regenerate: boolean;
  /** User turn this message edits; the backend drops its stored copy and every later row. */
  editUserTurn: { text: string; occurrence: number } | null;
  /** The message on view that a regenerate replaces. */
  shownUserTurn: { text: string; occurrence: number } | null;
  /** The newest saved message id on view at the send, or 0. */
  seen: number;
  /** Ids of the stored images, video and audio sent with the message. */
  mediaIds: string[];
  /** The models the message tags. */
  modelTags: readonly ModelTag[];
  /** The places in the message that the user did not write. */
  modelParts: ModelParts;
  /** For each sent original, the id of the file card it belongs to (SKY-782). */
  mediaCards: Record<string, string>;
  /** The binding the turn gives the chat when it creates it. */
  workspace: ChatWorkspace | null;
  /** The environment the turn gives the chat when it creates it. */
  environmentId: string | null;
  /** The MCP switches the turn gives the chat when it creates it in the local engine. */
  mcpServers?: Readonly<Record<string, boolean>>;
}

/** A turn that another tab, or this page before a reload, started. */
interface JoinedTurn {
  turnId: string;
  /** The chat showed the turn just now, so it stays busy while the join is under way. */
  goesOn: boolean;
}

/** Per-session mutable machinery that must never trigger a render. */
interface SessionRuntime {
  controller: AbortController | null;
  /** The server started the running turn: its conversation meta arrived. */
  started: boolean;
  /** The id of the latest turn that this tab followed, once the server named it. */
  turnId: string | null;
  /** The latest turn's own id of its message. */
  clientTurnId: string | null;
  /** The message of a running turn while the server did not answer yet if this tab can follow it. */
  joining: string | null;
  /** The turn that this tab followed to its end, stopped or lost. A read of the chat does not join it again. */
  leftTurn: string | null;
  /** The composer's pick when the user left this chat on the web. Its queued work still runs on it. */
  leftPick?: ModelPick;
  replyBuf: string;
  // Sticky overlay of wizard fields derived synchronously this session
  // (e.g. ``staged_dataset_id`` from an in-panel upload). The panel-only
  // flow has no ``wizardCtx`` to write into, so without this every turn
  // after the upload would lose the staged dataset and the agent would
  // ask the user to re-upload.
  persistentExtras: Partial<WizardState>;
  pendingRun: PendingRun | null;
  /** Index of the running turn's first assistant message; a steer adds more after it. */
  turnStart: number;
  /** Edit target of the latest run until the server confirms it saved the turn. */
  unsavedEdit: { text: string; occurrence: number } | null;
  /** The newest saved message id that the chat showed so far; an edit takes messages off the view. */
  seen: number;
  /** Where the latest turn runs; its approval confirm goes to the same place. */
  source: ApiSource;
  /** A hidden send that came during a manual /compact; it runs when the compaction ends. */
  afterCompact?: { message: Message; override?: WizardState; mode: InteractionMode } | null;
  /** Instructions of a `/compact` typed during a reply; it runs when the reply ends. */
  compactAfterTurn?: string | null;
  /** An edit cancelled a /compact the server may still save; read its cost when the turn ends. */
  syncCostAfterTurn?: "due" | "reading";
  /** Tools the user allowed for this chat; each turn sends them, the backend filters them. */
  chatAllowedTools: Set<string>;
}

/**
 * The media a turn sends: all of it, but only the originals (SKY-735) whose
 * file cards are in the turn's text. A card's id links its original
 * (SKY-782); a card sent before SKY-782 has none and keeps its original
 * only when its name's counts match.
 */
function messageMedia(media: AgentMessage["media"], content: string): AgentMessage["media"] {
  if (!media) return media;
  const files = splitPastes(content).files;
  const cards = new Set(files.flatMap((f) => (f.id ? [f.id] : [])));
  const legacy = keptOriginals(
    files.filter((f) => !f.id),
    media.filter((m) => m.kind === "document" && !m.card),
  );
  const kept = new Set([
    ...media.filter((m) => m.kind === "document" && m.card && cards.has(m.card)),
    ...legacy,
  ]);
  const next = media.filter((m) => m.kind !== "document" || kept.has(m));
  return next.length ? next : undefined;
}

/** The most live command output one tool row keeps; older text leaves from the start. */
export const LIVE_OUTPUT_MAX_CHARS = 16_000;

/** Add a live output chunk, mark text the server skipped, and keep only the newest text. */
export function tailOutput(live: string, chunk: string, skipped: boolean): string {
  const next = live + (skipped ? "\n…\n" : "") + chunk;
  return next.length > LIVE_OUTPUT_MAX_CHARS ? next.slice(-LIVE_OUTPUT_MAX_CHARS) : next;
}

/** Drop a tool call's live output; the saved chat and the final row keep only the result. */
function withoutLiveOutput(payload: Record<string, unknown> | undefined): Record<string, unknown> {
  const { liveOutput: _live, ...rest } = payload ?? {};
  return rest;
}

/** Drop the last `count` UTF-16 units of `text`, the earlier text a replacing patch replaces. */
function cutTail(text: string, count: number): string {
  return count > 0 ? text.slice(0, Math.max(0, text.length - count)) : text;
}

/** Fast mode for a turn: OpenRouter's, or a local CLI's that declares `fast_mode` and has no service tier. */
function turnFastMode(fast: boolean, sent: string | null): boolean {
  return sentFastMode(fast, sent) || (fast && !modelHasServiceTier(sent) && !!hostCliCapabilities(sent)?.has("fast_mode"));
}

/** Whether `model` has a plan mode; null while that is not known. Only a local CLI can have one. */
function hasPlanMode(model: string | null): boolean | null {
  const caps = hostCliCapabilities(model);
  if (caps) return caps.has("plan_mode");
  return model === null || isHostCliModelId(model) ? null : false;
}

/**
 * The plan-mode field of a turn, sent only to a local CLI that declares `plan_mode`, or whose list
 * does not say: the server refuses the turn when the CLI has no plan mode.
 */
export function cliTurnOptions(
  sent: string | null,
  mode: InteractionMode,
): Pick<GeneralistAgentRequest, "interaction_mode"> {
  return mode === "plan" && sent !== null && hasPlanMode(sent) !== false
    ? { interaction_mode: "plan" }
    : {};
}

/** The server's refusal of a turn while a scheduled run works, or whose history lacks that run's reply. */
export const SCHEDULE_RUNNING_CODE = "agent.schedule.running";

/** The message that a user turn of the chat holds. */
const messageOfTurn = ({ content, modelParts }: AgentMessage): Message =>
  asMessage({ text: content, modelParts: modelParts ?? NO_PARTS });

/** The part of a refused message that its text does not hold; undefined when there is none. */
function queuedTurn(m: Partial<QueuedTurn>): QueuedTurn | undefined {
  const { hidden, media, modelTags, compaction, editOf, wizardState } = m;
  return hidden || media?.length || modelTags?.length || compaction || editOf || wizardState
    ? { hidden, media, modelTags, compaction, editOf, wizardState }
    : undefined;
}

const isEngineChat = (chatId: string | null | undefined): boolean => {
  if (!chatId) return false;
  const { source, id } = parseSourceKey(chatId);
  return onEngine(source, id);
};

/** The place of the message that started a turn. The local chat engine names a turn by its own id, and it is the last one. */
const messageOf = (chatId: string | null, turnId: string, messages: readonly AgentMessage[]): number =>
  isEngineChat(chatId)
    ? messages.findLastIndex((m) => m.role === "user" && !m.steer)
    : messages.findIndex((m) => m.role === "user" && String(m.id) === turnId);

/** Whether a reply holds work of the agent, not only the start of its sandbox. */
function hasWork(m: AgentMessage): boolean {
  return Boolean(m.content || m.toolCalls?.length || m.thinkingSegments?.length || m.plan);
}

/**
 * Put the steps of a sandbox start on the reply that already shows them, else on the one at
 * `fallback`. A steer cuts a turn into more replies, but the turn has one start (SKY-1406).
 */
function withStartSteps(
  messages: AgentMessage[],
  turnStart: number,
  fallback: number,
  startSteps: AgentMessage["startSteps"],
): AgentMessage[] {
  const held = messages.findIndex((m, i) => i >= turnStart && m.startSteps);
  const at = held < 0 ? fallback : held;
  if (messages[at]?.role !== "assistant") return messages;
  return messages.map((m, i) => (i === at ? { ...m, startSteps } : m));
}

/**
 * The shown messages, when their newest reply is one that the saved chat does not have yet; else
 * null. The server saves the reply of a stopped turn only when the start of the sandbox ends
 * (SKY-1406). The saved chat still gives the steps of that start.
 */
function withUnsavedReply(shown: AgentMessage[], saved: AgentMessage[]): AgentMessage[] | null {
  const isWork = (m: AgentMessage) => m.role === "assistant" && hasWork(m);
  // A steer can follow the reply, so the newest user message does not have to be the asked one.
  const replyAt = shown.findLastIndex(isWork);
  const at = shown.findLastIndex((m, i) => i < replyAt && m.role === "user");
  const id = shown[at]?.id;
  const savedAt = id === undefined ? -1 : saved.findIndex((m) => m.role === "user" && m.id === id);
  if (savedAt < 0 || saved.slice(savedAt + 1).some(isWork)) return null;
  // Other later messages mean that the chat went on elsewhere, so the saved chat is right. A shown
  // message without an id is unsent, or a steer that the agent read as the stream ended.
  const later = (list: AgentMessage[], from: number) =>
    list.slice(from + 1).filter((m) => m.role === "user");
  const savedLater = later(saved, savedAt);
  const shownLater = later(shown, at);
  const same = shownLater.every((m, i) =>
    m.id === undefined
      ? !savedLater[i] || savedLater[i].content === m.content
      : savedLater[i]?.id === m.id,
  );
  if (!same || savedLater.length > shownLater.length) return null;
  // The steps are on the first reply of the turn, which can be above a steer.
  const startAt = saved.findLastIndex((m) => m.startSteps);
  const asked = saved.findLast((m, i) => i < startAt && m.role === "user")?.id;
  const askedAt = asked === undefined ? -1 : shown.findIndex((m) => m.id === asked);
  if (askedAt < 0) return shown;
  const first = shown.findIndex((m, i) => i > askedAt && m.role === "assistant");
  return withStartSteps(shown, askedAt + 1, first, saved[startAt]?.startSteps);
}

/** A message sent again stays in plan mode, or takes the chat's mode: a request for a plan must not change files. */
const keptMode = (m: AgentMessage): InteractionMode | undefined =>
  m.interactionMode === "plan" ? "plan" : undefined;

/**
 * The saved messages, plus the user turns at the chat's end that the server did not save: the user
 * stopped them early, or the server refused them for a scheduled run. Such a turn has no id and no
 * reply. One without the `unsent` mark can be saved all the same, so it counts only when the shown
 * chat has it once more than the saved one. After a refusal the last one is the refused message.
 */
function withUnsentTurns(shown: AgentMessage[], saved: AgentMessage[], refused: boolean): AgentMessage[] {
  const same = (list: AgentMessage[], content: string) =>
    list.filter((m) => m.role === "user" && !m.scheduled && !m.unsent && m.content === content).length;
  const kept: AgentMessage[] = [];
  // A stopped turn keeps its empty reply.
  let reply: AgentMessage[] = [];
  for (let at = shown.length - 1; at >= 0; at--) {
    const m = shown[at]!;
    if (m.role === "assistant" && !m.content && !m.toolCalls?.length) {
      reply = [m];
      continue;
    }
    if (m.role !== "user" || m.scheduled || m.id !== undefined) break;
    const once = same(shown.slice(0, at + 1), m.content) > same(saved, m.content);
    if ((refused || !m.hidden) && (m.unsent || once)) kept.unshift(m, ...reply);
    reply = [];
  }
  if (!kept.length) return saved;
  const last = kept.at(-1)!;
  return [...saved, ...kept.slice(0, -1), refused && last.role === "user" ? { ...last, unsent: true } : last];
}

/**
 * The saved time of the state on view after a write of this tab's turn.
 *
 * A write that replaced another state than the one on view leaves the time as
 * it is: something that this tab does not show was saved in between.
 */
function savedTimeAfter(shown: string | null, { updated_from: from, updated_at: at }: SavedTimes): string | null {
  if (!at) return shown;
  // A stored chat whose time was never read, so any saved time is newer.
  if (shown === null && from) return new Date(0).toISOString();
  const same = shown === null || (from && Date.parse(from) === Date.parse(shown));
  return same ? at : shown;
}

function blankSession(key: string): SessionView {
  return {
    key,
    conversationId: null,
    savedAt: null,
    keyPick: null,
    status: "idle",
    statusLabel: "",
    messages: [],
    error: null,
    errorCode: null,
    capacityFailures: 0,
    reconnect: null,
    pendingApprovals: [],
    inputs: [],
    contextUsage: null,
    contextUsageModel: null,
    turnModel: null,
    promptSuggestions: [],
    goal: null,
    compacting: null,
    interactionMode: "default",
    cliAccounts: {},
  };
}

function blankRuntime(): SessionRuntime {
  return {
    controller: null,
    started: false,
    turnId: null,
    clientTurnId: null,
    joining: null,
    leftTurn: null,
    replyBuf: "",
    persistentExtras: {},
    pendingRun: null,
    turnStart: 0,
    unsavedEdit: null,
    seen: 0,
    source: "local",
    chatAllowedTools: new Set(),
  };
}

/**
 * One question of a local CLI. `open`: the CLI waits for the answer. `sending`: the answer is on its way.
 * `late`: the CLI no longer waits, so the answer goes as the next message. A delivered answer or a dismissed
 * card removes the entry. `expired`: the CLI stopped waiting while the answer was on its way.
 */
interface InputEntry {
  request: UserInputRequestPayload;
  state: "open" | "sending" | "late";
  expired?: boolean;
}

/** The entries once the CLI stops waiting: an open question becomes late, or goes when `drop` is set. */
function endInputs(inputs: InputEntry[], drop = false): InputEntry[] {
  return inputs
    .filter((entry) => !drop || entry.state !== "open" || isToolCard(entry.request.requestId))
    .map((entry) => {
      if (isToolCard(entry.request.requestId)) return entry;
      return entry.state === "sending" ? { ...entry, expired: true } : { ...entry, state: "late" };
    });
}

/** The approvals that a turn's start or end leaves open. */
const openApprovals = (session: SessionView | undefined): PendingApprovalPayload[] =>
  (session?.pendingApprovals ?? []).filter((pa) => isToolCard(pa.id));

const requestsIn = (inputs: InputEntry[], state: InputEntry["state"]) =>
  inputs.filter((entry) => entry.state === state).map((entry) => entry.request);

/** Hold the fields a turn overrides, so every later turn of the chat sends them too. */
function keepExtras(rt: SessionRuntime, override: WizardState): void {
  const extras: Partial<WizardState> = { ...rt.persistentExtras, ...override };
  // An undefined key drops an older sticky value for this turn only; kept,
  // it would hide every later value the wizard snapshot holds for it.
  for (const [field, value] of Object.entries(override)) {
    if (value === undefined) delete extras[field as keyof WizardState];
  }
  rt.persistentExtras = extras;
}

// A manual /compact counts as busy: its chat must not be pruned mid-call,
// and the busy badges and counts must include it.
function isBusy(session: SessionView): boolean {
  return (
    session.status === "streaming" ||
    session.status === "queued" ||
    session.compacting?.reason === "manual"
  );
}

/** Whether the server ended or refused the work because the chat no longer exists. */
function isChatGone(code: string | undefined): boolean {
  return code === CHAT_DELETED || code === "agent.conversation.not_found";
}

/** The ids of the calls whose work still runs after the call itself ended. */
function leftRunning(messages: readonly AgentMessage[]): string[] {
  const agents = listSubagents(messages).filter((s) => worksInBackground(s.call));
  const shells = listBackgroundShells(messages).filter((s) => s.state === "running");
  return [...agents.map((s) => s.call.id), ...shells.map((s) => s.id)];
}

/** The folder of a chat on this Mac, whose own models a CLI can list. Null for a hosted chat. */
function localFolderOf(workspace: ChatWorkspace | null | undefined): string | null {
  return workspace?.provider === "local" ? workspaceFolder(workspace) : null;
}

/**
 * Multi-session generalist-agent manager. Every chat owns its own stream,
 * buffers, and abort controller, so switching threads or opening a new chat
 * never cancels work in progress — streams keep running in the background
 * and their state is re-attached when the user returns. Up to
 * ``MAX_PARALLEL_STREAMS`` turns run concurrently; further sends wait in a
 * FIFO queue. The returned state mirrors the previously single-session shape,
 * projected from whichever session is currently displayed.
 */
export function useGeneralistAgent(args: UseGeneralistAgentArgs): GeneralistAgentState {
  const { wizardState, trustMode, workspace = null, environmentId = null, mcpServers, rollsBack, side = false } = args;

  const keyCounterRef = React.useRef(1);
  const nextKey = React.useCallback(() => `session-${keyCounterRef.current++}`, []);

  const [sessions, setSessions] = React.useState<ReadonlyMap<string, SessionView>>(
    () => new Map([[INITIAL_SESSION_KEY, blankSession(INITIAL_SESSION_KEY)]]),
  );
  const sessionsRef = React.useRef(sessions);
  const [activeKey, setActiveKey] = React.useState(INITIAL_SESSION_KEY);
  const activeKeyRef = React.useRef(activeKey);

  const runtimesRef = React.useRef(new Map<string, SessionRuntime>());
  // The subagent calls that the user asked to stop and that have not ended yet.
  const stopAskedRef = React.useRef(new Set<string>());
  const streamingKeysRef = React.useRef(new Set<string>());
  const queueRef = React.useRef<string[]>([]);

  // Each chat's follow-ups sent mid-turn. Separate from the parallel-stream
  // queue above: these wait for their own chat's turn to end, then run in it.
  // Each queue's sender is attached by the effect further down.
  const [steerQueues] = React.useState(() => new Map<string, SteerQueue>());
  // Loads the CLI list a role set to run locally maps its model onto.
  useLocalStatus();
  const steerQueueFor = React.useCallback(
    (key: string): SteerQueue => {
      let queue = steerQueues.get(key);
      if (!queue) {
        queue = new SteerQueue(undefined, 20_000);
        steerQueues.set(key, queue);
      }
      return queue;
    },
    [steerQueues],
  );
  // The sent answers that hold text the user did not write, by their text. The server gives an answer
  // that the CLI dropped back as text only.
  const mixedAnswersRef = React.useRef(new Map<string, Message>());
  // An answer the CLI can no longer take goes to the agent as the chat's next message: now, or after
  // the running turn. An MCP server's form has no such message. Returns whether one goes.
  const sendLateAnswer = React.useCallback(
    (key: string, questions: UserInputQuestion[], answers: Record<string, Message[]>) => {
      const session = sessionsRef.current.get(key);
      const late = lateAnswerMessage(questions, answers, msg("agent.input.choose"), msg("agent.input.none"));
      if (!session || !asWritten(late).text) return false;
      const queue = steerQueueFor(key);
      if (isBusy(session)) queue.setBusy(true);
      queue.enqueue(late);
      return true;
    },
    [steerQueueFor],
  );
  const dropSteerQueue = React.useCallback(
    (key: string) => {
      steerQueues.get(key)?.clear();
      steerQueues.delete(key);
    },
    [steerQueues],
  );

  // The panel is client-only (ssr:false), so the localStorage read is
  // hydration-safe.
  const [model, setModelState] = React.useState<string | null>(
    () => composerSeed(isLocalMode()).model,
  );
  // Mirrored in a ref so the streaming closures (retry, regenerate) always
  // send the current choice without re-memoizing the run machinery.
  const modelRef = React.useRef<string | null>(model);
  const applyModel = React.useCallback((next: string | null) => {
    modelRef.current = next;
    setModelState(next);
  }, []);
  // The pick to give back after a chat that put its own key's model in the composer.
  const pickBeforeRef = React.useRef<{ model: string | null; effort: string | null } | null>(null);
  const [reasoningEffort, setReasoningEffortState] = React.useState<string | null>(() => {
    const { model: seeded, effort } = composerSeed(isLocalMode());
    return seedEffort(effort, isHostCliModelId(seeded));
  });
  const effortRef = React.useRef<string | null>(reasoningEffort);
  const setReasoningEffort = React.useCallback((next: string | null) => {
    effortRef.current = next;
    setReasoningEffortState(next);
  }, []);
  const [fastMode, setFastModeState] = React.useState(false);
  const fastRef = React.useRef(false);
  const setFastMode = React.useCallback((next: boolean) => {
    fastRef.current = next;
    setFastModeState(next);
  }, []);
  const [ultrafastMode, setUltrafastModeState] = React.useState(false);
  const ultrafastRef = React.useRef(false);
  const setUltrafastMode = React.useCallback((next: boolean) => {
    ultrafastRef.current = next;
    setUltrafastModeState(next);
  }, []);

  // Effect ordering guarantees this snapshot is current at send time: this
  // child hook's effects run before the parent panel's, so any same-commit
  // programmatic send sees the latest props.
  const snapshotRef = React.useRef({ wizardState, trustMode, workspace, environmentId, mcpServers });
  React.useEffect(() => {
    snapshotRef.current = { wizardState, trustMode, workspace, environmentId, mcpServers };
  }, [wizardState, trustMode, workspace, environmentId, mcpServers]);

  // Controllers of streams past ``done`` that stay open for the chat title.
  const openTailsRef = React.useRef(new Set<AbortController>());
  // The ids of the chats with a session, to see which of them close.
  const openChatsRef = React.useRef<ReadonlySet<string>>(new Set());
  // Streams that unmount aborts must not ask the gone panel to read titles.
  const unmountedRef = React.useRef(false);
  React.useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
    };
  }, []);

  const callbacksRef = React.useRef<{
    onToolStart: UseGeneralistAgentArgs["onToolStart"];
    onToolEnd: UseGeneralistAgentArgs["onToolEnd"];
    onConversationMeta: UseGeneralistAgentArgs["onConversationMeta"];
    onAfterWake: UseGeneralistAgentArgs["onAfterWake"];
    onConversationTitle: UseGeneralistAgentArgs["onConversationTitle"];
    onConversationTitleMissed: UseGeneralistAgentArgs["onConversationTitleMissed"];
    onTurnStart: UseGeneralistAgentArgs["onTurnStart"];
    onAccountSwitched: UseGeneralistAgentArgs["onAccountSwitched"];
  }>({
    onToolStart: args.onToolStart,
    onToolEnd: args.onToolEnd,
    onConversationMeta: args.onConversationMeta,
    onAfterWake: args.onAfterWake,
    onConversationTitle: args.onConversationTitle,
    onConversationTitleMissed: args.onConversationTitleMissed,
    onTurnStart: args.onTurnStart,
    onAccountSwitched: args.onAccountSwitched,
  });
  React.useEffect(() => {
    callbacksRef.current = {
      onToolStart: args.onToolStart,
      onToolEnd: args.onToolEnd,
      onConversationMeta: args.onConversationMeta,
      onAfterWake: args.onAfterWake,
      onConversationTitle: args.onConversationTitle,
      onConversationTitleMissed: args.onConversationTitleMissed,
      onTurnStart: args.onTurnStart,
      onAccountSwitched: args.onAccountSwitched,
    };
  }, [
    args.onToolStart,
    args.onToolEnd,
    args.onConversationMeta,
    args.onAfterWake,
    args.onConversationTitle,
    args.onConversationTitleMissed,
    args.onTurnStart,
    args.onAccountSwitched,
  ]);

  // The ref is updated synchronously with every commit so stream callbacks and
  // same-tick sends always read post-mutation state, never a stale render.
  const commit = React.useCallback((mutate: (draft: Map<string, SessionView>) => void) => {
    const next = new Map(sessionsRef.current);
    mutate(next);
    sessionsRef.current = next;
    setSessions(next);
  }, []);

  const patchSession = React.useCallback(
    (key: string, patch: Partial<SessionView>) => {
      commit((draft) => {
        const cur = draft.get(key);
        if (cur) draft.set(key, { ...cur, ...patch });
      });
    },
    [commit],
  );

  const setCliAccount = React.useCallback(
    (provider: string, account: string) => {
      const key = activeKeyRef.current;
      const picks = sessionsRef.current.get(key)?.cliAccounts;
      patchSession(key, { cliAccounts: { ...picks, [provider]: account } });
    },
    [patchSession],
  );
  const patchInputs = React.useCallback(
    (key: string, updater: (prev: InputEntry[]) => InputEntry[]) => {
      commit((draft) => {
        const cur = draft.get(key);
        if (cur) draft.set(key, { ...cur, inputs: updater(cur.inputs) });
      });
    },
    [commit],
  );
  const dropLateInputs = React.useCallback(
    (key: string) => patchInputs(key, (inputs) => inputs.filter((entry) => entry.state !== "late")),
    [patchInputs],
  );

  const setInteractionMode = React.useCallback(
    (next: InteractionMode) => {
      // A chat that the user did not send in yet has no session; the choice starts it.
      const key = activeKeyRef.current;
      commit((draft) => {
        draft.set(key, { ...(draft.get(key) ?? blankSession(key)), interactionMode: next });
      });
    },
    [commit],
  );

  const patchApprovals = React.useCallback(
    (key: string, updater: (prev: PendingApprovalPayload[]) => PendingApprovalPayload[]) => {
      commit((draft) => {
        const cur = draft.get(key);
        if (cur) draft.set(key, { ...cur, pendingApprovals: updater(cur.pendingApprovals) });
      });
    },
    [commit],
  );

  const patchMessages = React.useCallback(
    (key: string, updater: (prev: AgentMessage[]) => AgentMessage[]) => {
      commit((draft) => {
        const cur = draft.get(key);
        if (!cur) return;
        const nextMessages = updater(cur.messages);
        if (nextMessages !== cur.messages) draft.set(key, { ...cur, messages: nextMessages });
      });
    },
    [commit],
  );

  const getRuntime = React.useCallback((key: string): SessionRuntime => {
    let rt = runtimesRef.current.get(key);
    if (!rt) {
      rt = blankRuntime();
      runtimesRef.current.set(key, rt);
    }
    return rt;
  }, []);

  const setModel = React.useCallback(
    (next: string | null) => {
      pickBeforeRef.current = null;
      applyModel(next);
      if (!isLocalMode()) patchSession(activeKeyRef.current, { keyPick: isSavedKeyPick(next) ? next : null });
    },
    [applyModel, patchSession],
  );

  /** The pick a chat's turn runs on. A chat in the background must not take the payer of the open one. */
  const pickOf = React.useCallback((key: string) => {
    const left = key === activeKeyRef.current ? undefined : runtimesRef.current.get(key)?.leftPick;
    return left ?? { model: modelRef.current, effort: effortRef.current };
  }, []);

  const setActive = React.useCallback(
    (key: string) => {
      // The Mac app keeps one pick for all chats. On the web, a chat brings its own key's model,
      // and that model leaves with it. A pick the user made by hand stays in the composer, as
      // each model choice does, until the user or a chat with its own key changes it.
      if (!isLocalMode() && key !== activeKeyRef.current) {
        // A chat that was just dropped has no queued work and must not get a runtime again.
        if (sessionsRef.current.has(activeKeyRef.current)) {
          getRuntime(activeKeyRef.current).leftPick = { model: modelRef.current, effort: effortRef.current };
        }
        const keyPick = sessionsRef.current.get(key)?.keyPick ?? null;
        const before = pickBeforeRef.current;
        if (keyPick && keyPick !== modelRef.current) {
          pickBeforeRef.current ??= { model: modelRef.current, effort: effortRef.current };
          applyModel(keyPick);
          setReasoningEffort(null);
        } else if (!keyPick && before) {
          pickBeforeRef.current = null;
          applyModel(before.model);
          setReasoningEffort(before.effort);
        }
      }
      activeKeyRef.current = key;
      setActiveKey(key);
    },
    [applyModel, getRuntime, setReasoningEffort],
  );

  const appendReply = React.useCallback(
    (key: string, chunk: string, replace = 0) => {
      patchMessages(key, (prev) => {
        const last = prev[prev.length - 1];
        if (!last || last.role !== "assistant") return prev;
        const next = prev.slice();
        next[next.length - 1] = { ...last, content: cutTail(last.content, replace) + chunk };
        return next;
      });
    },
    [patchMessages],
  );

  const pushToolCall = React.useCallback(
    (key: string, call: AgentToolCall) => {
      patchMessages(key, (prev) => {
        const last = prev[prev.length - 1];
        if (!last || last.role !== "assistant") return prev;
        const next = prev.slice();
        next[next.length - 1] = { ...last, toolCalls: placeToolCall(last.toolCalls ?? [], call) };
        return next;
      });
    },
    [patchMessages],
  );

  // The turn's thinking lives on its newest assistant message, so a steer's
  // fresh bubble starts its own segments.
  const patchThinking = React.useCallback(
    (
      key: string,
      update: (
        segments: readonly ThinkingSegment[],
        toolCount: number,
        since: number | null,
      ) => readonly ThinkingSegment[],
    ) => {
      patchMessages(key, (prev) => {
        const last = prev[prev.length - 1];
        if (!last || last.role !== "assistant") return prev;
        const segments = last.thinkingSegments ?? [];
        const nextSegments = update(
          segments,
          last.toolCalls?.length ?? 0,
          lastEventAt(segments, last.toolCalls ?? []),
        );
        if (nextSegments === segments) return prev;
        const next = prev.slice();
        next[next.length - 1] = { ...last, thinkingSegments: nextSegments };
        return next;
      });
    },
    [patchMessages],
  );

  const finishToolCall = React.useCallback(
    (
      key: string,
      id: string,
      nextStatus: "done" | "error",
      result?: unknown,
      extra?: Record<string, unknown>,
    ) => {
      patchMessages(key, (prev) => {
        const last = prev[prev.length - 1];
        if (!last || last.role !== "assistant" || !last.toolCalls?.length) return prev;
        const next = prev.slice();
        next[next.length - 1] = {
          ...last,
          toolCalls: last.toolCalls.map((t) =>
            t.id === id
              ? {
                  ...t,
                  status: nextStatus,
                  endedAt: Date.now(),
                  // The final result replaces the live output, as in the Codex app.
                  payload: { ...withoutLiveOutput(t.payload), ...extra, result },
                }
              : t,
          ),
        };
        return next;
      });
    },
    [patchMessages],
  );

  // One SSE batch is about 100 ms of output, so each chunk is one state update.
  const appendToolOutput = React.useCallback(
    (key: string, id: string, chunk: string, skipped: boolean, replace = 0) => {
      patchMessages(key, (prev) => {
        const last = prev[prev.length - 1];
        if (!last || last.role !== "assistant" || !last.toolCalls?.length) return prev;
        let changed = false;
        const toolCalls = last.toolCalls.map((t) => {
          if (t.id !== id || t.status !== "running") return t;
          changed = true;
          const live = typeof t.payload?.liveOutput === "string" ? t.payload.liveOutput : "";
          const liveOutput = tailOutput(cutTail(live, replace), chunk, skipped);
          return { ...t, payload: { ...(t.payload ?? {}), liveOutput } };
        });
        if (!changed) return prev;
        const next = prev.slice();
        next[next.length - 1] = { ...last, toolCalls };
        return next;
      });
    },
    [patchMessages],
  );

  // A subagent's text and thinking, kept on its call in the shape the saved turn has (SKY-1341).
  const appendTranscript = React.useCallback(
    (key: string, id: string, kind: "text" | "thinking", chunk: string, replace: number) => {
      patchMessages(key, (prev) => {
        const last = prev[prev.length - 1];
        // An empty chunk that takes nothing back changes nothing, so it writes no new message.
        if (!chunk && !replace) return prev;
        if (!last || last.role !== "assistant" || !last.toolCalls?.length) return prev;
        const tools = last.toolCalls.filter((t) => t.payload?.parentId === id).length;
        let changed = false;
        const toolCalls = last.toolCalls.map((t) => {
          if (t.id !== id || t.status !== "running") return t;
          changed = true;
          const transcript = addTranscriptChunk(transcriptOf(t.payload), kind, chunk, replace, tools, Date.now());
          return { ...t, payload: { ...(t.payload ?? {}), transcript } };
        });
        if (!changed) return prev;
        const next = prev.slice();
        next[next.length - 1] = { ...last, toolCalls };
        return next;
      });
    },
    [patchMessages],
  );

  // An artifact call's text, streamed into its placeholder row's arguments.
  const appendToolContent = React.useCallback(
    (key: string, id: string, chunk: string) => {
      patchMessages(key, (prev) => {
        const last = prev[prev.length - 1];
        if (!last || last.role !== "assistant" || !last.toolCalls?.length) return prev;
        let changed = false;
        const toolCalls = last.toolCalls.map((t) => {
          if (t.id !== id || t.status !== "running") return t;
          changed = true;
          const args = (t.payload?.arguments ?? {}) as Record<string, unknown>;
          const content = typeof args.content === "string" ? args.content : "";
          return { ...t, payload: { ...(t.payload ?? {}), arguments: { ...args, content: content + chunk } } };
        });
        if (!changed) return prev;
        const next = prev.slice();
        next[next.length - 1] = { ...last, toolCalls };
        return next;
      });
    },
    [patchMessages],
  );

  /** Flag or clear a call the auto-review stopped, so its turn's header counts only calls that did not run. */
  const markAutoReviewDenied = React.useCallback(
    (key: string, id: string, denied: boolean) => {
      patchMessages(key, (prev) => withAutoReviewDenied(prev, id, denied));
    },
    [patchMessages],
  );

  const eventContext = React.useCallback((key: string): SessionEventContext => {
    return {
      isActive: activeKeyRef.current === key,
      sessionKey: key,
      conversationId: sessionsRef.current.get(key)?.conversationId ?? null,
    };
  }, []);

  // ``pumpQueue`` (below) and ``startStream`` are mutually recursive: a
  // finished stream frees a slot, which starts the next queued stream. The
  // back-edge goes through a state tick — releasing a slot bumps the tick and
  // the pump effect runs on the next commit, so neither callback needs the
  // other in scope at declaration time.
  const [pumpTick, setPumpTick] = React.useState(0);
  const requestPump = React.useCallback(() => setPumpTick((t) => t + 1), []);

  // It can start the stream of a turn again, so it comes after `startStream`.
  const showSavedRef = React.useRef<(key: string, saved: ConversationDetail, rejoin: boolean) => void>(() => {});
  const startStream = React.useCallback(
    (key: string, run: PendingRun, joined: JoinedTurn | null = null) => {
      const rt = getRuntime(key);
      // The Mac app's own server ends a turn with its client, but not one that a CLI began by itself.
      const detached = !isLocalMode() || joined !== null;
      const controller = new AbortController();
      rt.controller = controller;
      // The chat stops at once. The connection closes after the server knows that the user stopped the turn.
      const connection = new AbortController();
      controller.signal.addEventListener("abort", () => {
        // Without a stop by the user a detached turn goes on, and this tab only leaves it.
        if (controller.signal.reason !== USER_STOP) return connection.abort();
        // A turn that did not start has no work to end, and an open connection could still send it.
        if (!rt.started) {
          connection.abort();
          // The server can have the request all the same, and nothing else would end that turn.
          if ((detached && !joined) || isEngineTurn(steerKey)) void stopTurn(steerKey, source, true);
          return;
        }
        rt.leftTurn = rt.turnId;
        const closing = setTimeout(() => connection.abort(), STOP_WAIT_MS);
        void (detached ? stopTurn(steerKey, source, true) : stopTurn(steerKey, source)).then(() => {
          clearTimeout(closing);
          connection.abort();
        });
      });
      rt.started = false;
      rt.turnId = joined?.turnId ?? null;
      rt.clientTurnId = run.clientTurnId;
      // Labels can land after `done`, when the next turn may have moved rt on.
      let turnStart = 0;
      let steerAnchor: AgentMessage | undefined;
      // A joined turn changes nothing in the chat before the server lets this tab follow it.
      let begun = false;
      // The events before a join are old: they only show, and no page or setting changes again for them.
      let replaying = false;
      // The reply `done` landed on; stats that arrive after it belong there.
      let replyAt: number | null = null;
      // A turn that ran a tool may have changed files or spent model steps, so
      // a capacity error after it gets only the manual retry (SKY-705).
      let ranTools = false;
      let pendingSeq = 0;
      // The placeholder row of each pending call in the current model step, by its
      // `tool_pending` index, so an artifact call's streamed text reaches its row.
      const pendingRows = new Map<number, string>();
      // Rows for calls the model wrote but never ran (a failed parse, a
      // denied step) must not outlive the turn as spinning pills.
      const dropPendingRows = () =>
        patchMessages(key, (prev) => {
          const last = prev[prev.length - 1];
          if (!last || last.role !== "assistant" || !last.toolCalls?.length) return prev;
          const kept = dropPendingToolCalls(last.toolCalls);
          if (kept.length === last.toolCalls.length) return prev;
          const next = prev.slice();
          next[next.length - 1] = {
            ...last,
            toolCalls: kept,
            ...(last.thinkingSegments
              ? { thinkingSegments: shiftPastDropped(last.toolCalls, last.thinkingSegments) }
              : {}),
            ...(last.narration
              ? { narration: shiftPastDropped(last.toolCalls, last.narration) }
              : {}),
          };
          return next;
        });
      streamingKeysRef.current.add(key);
      // After ``done`` the stream can stay open for the chat title, but it no
      // longer holds a slot. It still holds a connection, so the oldest such
      // tail closes when it would push the connections past the cap.
      while (openTailsRef.current.size + streamingKeysRef.current.size > MAX_PARALLEL_STREAMS) {
        const oldest = openTailsRef.current.values().next().value;
        if (!oldest) break;
        openTailsRef.current.delete(oldest);
        oldest.abort();
      }
      // Set at ``done``: a late error, or any event but the title and the
      // final stats, must not touch the turn that runs next.
      let settled = false;
      const ended = () => controller.signal.aborted || settled;
      const turnPick = run.pick;

      // What the composer shows now, because the engine gives a waiting message its model when it takes it.
      const followUp = async (item: PendingMessage): Promise<GeneralistAgentRequest | null> => {
        const id = sessionsRef.current.get(key)?.conversationId;
        if (!id) return null;
        const chatId = parseSourceKey(id).id;
        const { model, effort } = pickOf(key);
        const [fast, ultrafast, picks] = [fastRef.current, ultrafastRef.current, readOptionPicks()];
        const { trustMode, workspace } = snapshotRef.current;
        const accounts = sessionsRef.current.get(key)?.cliAccounts ?? {};
        const mode = item.mode ?? "default";
        const sentModel = await localAgentModel(model, false, false, { chat: chatId, picks: accounts, folder: localFolderOf(workspace) });
        const options = cliTurnOptions(sentModel, mode);
        if (mode === "plan" && !options.interaction_mode) return null;
        return {
          user_message: item.text,
          chat_history: [],
          wizard_state: {},
          trust_mode: supportedChatMode(trustMode, hostCliChatModes(sentModel)),
          conversation_id: chatId,
          model: sentModel ?? undefined,
          reasoning_effort: localAgentEffort(model, effort, sentModel, false) ?? undefined,
          fast_mode: turnFastMode(fast, sentModel) || undefined,
          ultrafast_mode: sentFastMode(ultrafast, sentModel) || undefined,
          model_options: turnModelOptions(sentModel, picks),
          ...options,
          cli_account: pickedCliAccount(accounts, sentModel),
          media_ids: item.extra?.media?.map((file) => file.id),
        };
      };

      const begin = () => {
        if (begun) return;
        begun = true;
        rt.joining = null;
        rt.replyBuf = "";
        // The replay brings the reply and the steers of the turn, so what is saved of them goes.
        if (joined) {
          rt.started = true;
          // A read of the chat can move the message before the server answers.
          const at = messageOf(savedId, joined.turnId, sessionsRef.current.get(key)?.messages ?? []);
          if (at >= 0) run.userIndex = at;
          patchMessages(key, (prev) => [...prev.slice(0, run.userIndex + 1), { role: "assistant", content: "", toolCalls: [] }]);
        }
        rt.turnStart = turnStart = Math.max(0, (sessionsRef.current.get(key)?.messages.length ?? 1) - 1);
        steerAnchor = sessionsRef.current.get(key)?.messages[turnStart - 1];
        patchSession(key, {
          status: "streaming",
          statusLabel: msg("auto.features.agent.panel.hooks.use.generalist.agent.literal.1"),
          ...(joined ? {} : { turnModel: turnPick.model ?? "" }),
          error: null,
          errorCode: null,
          pendingApprovals: openApprovals(sessionsRef.current.get(key)),
          inputs: endInputs(sessionsRef.current.get(key)?.inputs ?? [], true),
        });
        patchThinking(key, (segments, toolCount) => startThinking(segments, Date.now(), toolCount));
        steerQueue.openTurn({
          ...engineSteerChannel(steerKey, agentSteerChannel(steerKey, applySteer, source), onEngine(source, saved?.id, turnPick.model), followUp),
          plans: run.interactionMode === "plan",
        });
      };
      const patchLast = (fn: (last: AgentMessage) => AgentMessage) =>
        patchMessages(key, (prev) => {
          const last = prev[prev.length - 1];
          if (!last || last.role !== "assistant") return prev;
          const next = prev.slice();
          next[next.length - 1] = fn(last);
          return next;
        });
      const pushNotice = (notice: ProviderNotice) =>
        patchLast((last) => ({
          ...last,
          notices: [...(last.notices ?? []), { ...notice, at: Date.now() }],
        }));

      const releaseSlot = () => {
        rt.controller = null;
        rt.leftTurn = rt.turnId;
        rt.joining = null;
        endComputerTurn(sessionsRef.current.get(key)?.conversationId, rt.started);
        if (streamingKeysRef.current.delete(key)) requestPump();
      };

      // A chat stays where it started; a new chat starts on the side picked
      // in the header. The composer lists that side's models, so the turn
      // sends the pick resolved for that side.
      const savedId = sessionsRef.current.get(key)?.conversationId ?? null;
      const saved = savedId ? parseSourceKey(savedId) : null;
      const source: ApiSource = saved ? saved.source : webPicked() ? "hosted" : "local";
      rt.source = source;
      const onTurnEnd = joined ? undefined : callbacksRef.current.onTurnStart?.(source, turnPick.model);
      // A new chat's first turn waits for a model title until it comes.
      let titleWait: { id: string; cutTitle: string } | null = null;
      const steerKey = run.clientTurnId;
      const steerQueue = steerQueueFor(key);
      const applySteer = ({ ids, text, modelParts, media, message_id }: SteerApplied) => {
        if (!steerQueue.applied(ids)) return;
        if (!text.trim() && !media?.length) return;
        const message: AgentMessage = {
          role: "user", content: text, steer: true, createdAt: Date.now(),
          ...(modelParts?.length ? { modelParts } : {}),
          ...(media?.length ? { media } : {}),
          ...(message_id !== undefined ? { id: message_id } : {}),
        };
        const previousAnchor = steerAnchor;
        steerAnchor = message;
        if (rt.controller !== controller) {
          patchMessages(key, (prev) => {
            const index = previousAnchor ? prev.indexOf(previousAnchor) : -1;
            if (index < 0) return prev;
            let end = index + 1;
            while (end < prev.length && prev[end]?.role !== "user") end++;
            return [...prev.slice(0, end), message, ...prev.slice(end)];
          });
          return;
        }
        dropPendingRows();
        replyBeforeSteer = (replyBeforeSteer ?? "") + rt.replyBuf;
        rt.replyBuf = "";
        patchThinking(key, (segments) => closeThinking(segments, Date.now()));
        patchMessages(key, (prev) => {
          const last = prev[prev.length - 1];
          const kept = last && last.role === "assistant" &&
            !hasWork(last) && !last.commentary && !last.startSteps
            ? prev.slice(0, -1) : prev;
          // The bubble that goes can hold the turn's to-do list.
          const todos = kept === prev ? undefined : last?.todos;
          return [...kept, message,
            { role: "assistant", content: "", toolCalls: [], ...(todos ? { todos } : {}) }];
        });
      };
      // The reply bubble closed by the latest applied steer, which the
      // finished turn's `assistant_message` may repeat.
      let replyBeforeSteer: string | null = null;
      if (!joined || joined.goesOn) begin();
      else rt.joining = run.message;

      // Every stream callback short-circuits on ``ended()`` (the final stats
      // only on the abort) so a slow stream replaced by a fresh ``send`` (or
      // by the unmount-time abort) cannot leak state writes or window events
      // into the live view.
      const hosted = source === "hosted";
      const turnModel = turnPick.model;
      // The label names what the turn still waits for: an approval, then a question, else it goes on.
      const waitLabel = (busy = msg("auto.features.agent.panel.hooks.use.generalist.agent.literal.3")) => {
        const session = sessionsRef.current.get(key);
        if (session?.pendingApprovals.length) {
          return msg("auto.features.agent.panel.hooks.use.generalist.agent.literal.2");
        }
        if (session?.inputs.some((entry) => entry.state === "open")) return msg("agent.input.waiting");
        return busy;
      };
      if (!joined && !side) rememberComposerPick(isLocalMode(), turnPick.model, turnPick.effort);
      // The model list can take a while, and the turn keeps what the user chose when they sent it.
      const [pickedEffort, pickedFast, pickedUltrafast] = [turnPick.effort, fastRef.current, ultrafastRef.current];
      const optionPicks = readOptionPicks();
      const cliAccounts = sessionsRef.current.get(key)?.cliAccounts ?? {};
      const pickedMode = run.interactionMode;
      let turnLists: TurnLists | null = null;
      const listed = (lists: TurnLists) => (turnLists = lists);
      const of = { chat: saved?.id ?? null, picks: cliAccounts, folder: localFolderOf(run.workspace), listed };
      const resolved = Promise.all([
        joined ? null : localAgentModel(turnModel, hosted, false, of),
        joined || saved ? null : settledWorkspace(run.workspace),
      ]).then(
        ([model, workspace]) => ({ model, workspace, refusal: null }),
        (error: Error) => ({ model: null, workspace: null, refusal: error.message }),
      );
      void resolved.then(({ model: sentModel, workspace, refusal }) => {
        // A turn whose model is not known ends as a failed turn, so its message stays and can go again.
        const turnOptions = cliTurnOptions(sentModel, pickedMode);
        // In its normal mode the model could change the files that the user only wanted a plan for.
        const cannotPlan = pickedMode === "plan" && !turnOptions.interaction_mode;
        const stream: typeof streamGeneralistAgent =
          refusal !== null
            ? async (_request, handlers) => handlers.onError(refusal)
            : cannotPlan
              ? async (_request, handlers) => handlers.onError("", I18N_KEY.AGENT_CLI_NO_PLAN_MODE)
              : streamGeneralistAgent;
        return stream(
          joined ? { turnId: joined.turnId, conversationId: saved?.id, steerKey } : {
            user_message: run.message,
            chat_history: run.chatHistory,
            wizard_state: run.wizardState,
            trust_mode: supportedChatMode(run.trustMode, hostCliChatModes(sentModel)),
            conversation_id: saved?.id ?? null,
            regenerate: run.regenerate,
            edit_user_text: run.editUserTurn?.text,
            edit_user_occurrence: run.editUserTurn?.occurrence,
            ...(!hosted && run.shownUserTurn ? { shown_user: run.shownUserTurn } : {}),
            seen_message_id: run.seen || undefined,
            locale: getActiveLocale(),
            timezone: browserTimeZone(),
            model: sentModel ?? undefined,
            reasoning_effort:
              localAgentEffort(turnModel, pickedEffort, sentModel, hosted) ??
              undefined,
            fast_mode: turnFastMode(pickedFast, sentModel) || undefined,
            ultrafast_mode: sentFastMode(pickedUltrafast, sentModel) || undefined,
            model_options: hosted ? undefined : turnModelOptions(sentModel, optionPicks),
            ...turnOptions,
            code_mode: readPref("agentCodeMode") || undefined,
            cli_account: pickedCliAccount(cliAccounts, sentModel),
            // Always sent: the Mac keeps both for turns without a window, where "not sent" means unknown.
            prompt_suggestions: readDevicePrefs().suggestions,
            command_sandbox: readPref("agentCommandSandbox"),
            ...(!hosted && Object.keys(cliAccounts).length ? { subagent_accounts: cliAccounts } : {}),
            steer_key: steerKey,
            compaction_summary: run.compactionSummary,
            chat_allowed_tools: [...rt.chatAllowedTools],
            ...(run.mediaIds.length ? { media_ids: run.mediaIds } : {}),
            ...(run.modelTags.length ? { model_tags: [...run.modelTags] } : {}),
            ...(run.modelParts.length
              ? { model_parts: partsToWire({ text: run.message, modelParts: run.modelParts }) }
              : {}),
            ...(Object.keys(run.mediaCards).length ? { media_cards: run.mediaCards } : {}),
            ...(workspace ? { workspace: rawWorkspace(workspace)! } : {}),
            ...(workspace?.extras
              ? { extra_repositories: rawExtras(workspace) }
              : {}),
            ...(!saved && run.environmentId ? { environment_id: run.environmentId } : {}),
            ...(run.mcpServers && Object.keys(run.mcpServers).length ? { mcp_servers: run.mcpServers } : {}),
            ...(detached ? { detach: true, client_turn_id: run.clientTurnId } : {}),
          },
          {
            signal: connection.signal,
            onReconnect: (progress) => {
              if (ended() || !begun) return;
              patchSession(key, { reconnect: progress });
            },
            onFollow: () => {
              if (!ended()) begin();
            },
            onReplay: (old) => {
              replaying = old;
            },
            onGone: async ({ conversationId, hadEvents }) => {
              if (ended()) return null;
              // The chat on view is the saved one already, and its next read shows the end of the turn.
              if (!begun) {
                releaseSlot();
                return null;
              }
              const known = sessionsRef.current.get(key)?.conversationId;
              const id = known ?? (conversationId ? sourceKey(source, conversationId) : null);
              if (!id) return CONNECTION_LOST;
              const { detail, missing } = await loadConversation(id);
              // The user can stop the turn or send another message during the read.
              if (ended()) return null;
              if (!detail) return missing ? CHAT_DELETED : CONNECTION_LOST;
              settled = true;
              releaseSlot();
              showSavedRef.current(key, detail, hadEvents);
              return null;
            },
            onMediaNotice: () => {
              if (!ended() && !replaying) toast.info(msg("agent.media.reference_only"));
            },
            onCompactionStart: ({ reason, summarizedTurns }) => {
              if (ended()) return;
              patchSession(key, {
                compacting: {
                  reason: reason === "manual" ? "manual" : "threshold",
                  summarizedTurns,
                  startedAt: Date.now(),
                },
              });
            },
            onCompaction: (raw) => {
              if (ended()) return;
              const entry = parseCompaction(raw);
              if (entry) {
                const anchor = compactionAnchor(run.historyIndices, entry.keptTurns, run.userIndex);
                patchMessages(key, (prev) => withCompaction(prev, anchor, entry));
              }
              patchSession(key, { compacting: null });
            },
            onCompactionError: ({ cents }) => {
              if (ended()) return;
              if (cents) patchMessages(key, (prev) => withSideCents(prev, run.userIndex, cents));
              patchSession(key, { compacting: null });
            },
            onSteerApplied: (ev) => {
              if (ended()) return;
              applySteer(ev);
            },
            onConversationMeta: (ev) => {
              if (ended()) return;
              if (!ev.conversation_id) return;
              rt.unsavedEdit = null;
              rt.turnId = ev.turn_id ?? null;
              const id = sourceKey(source, ev.conversation_id);
              rt.started = true;
              startComputerTurn(id);
              // The server starts a title only for a new chat with a cut title.
              if (savedId === null && ev.title && !titleWait) titleWait = { id, cutTitle: ev.title };
              patchSession(key, {
                conversationId: id,
                savedAt: savedTimeAfter(sessionsRef.current.get(key)?.savedAt ?? null, ev),
              });
              const messageId = ev.user_message_id;
              if (messageId !== undefined) {
                patchMessages(key, (prev) =>
                  prev[run.userIndex]?.role === "user"
                    ? prev.map((m, i) => (i === run.userIndex ? { ...m, id: messageId } : m))
                    : prev,
                );
              }
              // The chat is listed already, and its title can be newer than the one at the turn's start.
              if (joined) return;
              callbacksRef.current.onConversationMeta?.(
                id,
                ev.title,
                eventContext(key),
                ev.updated_at,
              );
              if (ev.after_wake) callbacksRef.current.onAfterWake?.(id);
            },
            onSubagentWaiting: ({ id, waiting }) => {
              if (ended()) return;
              patchMessages(key, (prev) => withSubagentWaiting(prev, id, waiting));
            },
            onBackgroundEnd: (end) => {
              if (ended()) return;
              patchMessages(key, (prev) => withBackgroundEnd(prev, end));
            },
            // The title can land after ``done``, while the next turn runs, so
            // it only renames the history row and never touches ``rt``.
            onConversationTitle: (ev) => {
              if (!ev.conversation_id) return;
              // An empty title means the server made none, so no reload can find one.
              titleWait = null;
              if (!ev.title) return;
              callbacksRef.current.onConversationTitle?.(
                sourceKey(source, ev.conversation_id),
                ev.title,
                ev.cut_title,
              );
            },
            onReasoningPatch: (chunk, replace) => {
              if (ended()) return;
              patchThinking(key, (segments, toolCount, since) =>
                appendReasoning(segments, chunk, Date.now(), toolCount, since, replace),
              );
            },
            onThinkingSummary: ({ index, text }) => {
              if (ended()) return;
              patchMessages(key, (prev) => summarizeThinking(prev, turnStart, index, text));
            },
            onPlan: (text) => {
              if (ended()) return;
              // The plan of a turn in plan mode is a proposal that the user can run.
              const proposed = (joined ? pickedMode : turnOptions.interaction_mode) === "plan";
              patchLast((last) => ({
                ...last,
                plan: text,
                ...(proposed ? { proposedPlan: true } : {}),
              }));
            },
            onStartSteps: (steps) => {
              if (ended()) return;
              const now = replaying ? null : Date.now();
              patchMessages(key, (prev) => {
                const before = prev.find((m, i) => i >= turnStart && m.startSteps)?.startSteps;
                const timed = withStarts(steps, before, now);
                return withStartSteps(prev, turnStart, prev.length - 1, timed);
              });
            },
            onUserInputRequest: (ev) => {
              if (ended()) return;
              patchInputs(key, (inputs) => [
                ...inputs.filter((entry) => entry.request.requestId !== ev.requestId),
                { request: ev, state: "open" },
              ]);
              patchSession(key, { statusLabel: waitLabel() });
            },
            onUserInputResolved: (requestId, expired) => {
              if (ended()) return;
              // With no answer the user may still give one, or be in the middle of it, so the card stays.
              patchInputs(key, (inputs) => [
                ...inputs.filter((entry) => entry.request.requestId !== requestId),
                ...(expired ? endInputs(inputs.filter((entry) => entry.request.requestId === requestId)) : []),
              ]);
              patchSession(key, { statusLabel: waitLabel() });
            },
            onUserInputUndelivered: ({ questions, answers }) => {
              // Not `ended()`: the CLI can drop the answer as its turn ends.
              if (controller.signal.aborted) return;
              const values = Object.entries(answers).map(
                ([id, list]) => [id, list.map((value) => mixedAnswersRef.current.get(value) ?? value)] as const,
              );
              if (sendLateAnswer(key, questions, Object.fromEntries(values))) toast.info(msg("agent.input.sent_as_message"));
              else toast.error(msg("agent.input.submit_failed"));
            },
            onTodoUpdate: (todos) => {
              if (ended()) return;
              patchLast((last) => ({ ...last, todos }));
            },
            onContextUsage: (usage, live) => {
              if (ended()) return;
              const session = sessionsRef.current.get(key);
              const earlier = session?.contextUsageModel === turnModel ? session.contextUsage : null;
              patchSession(key, {
                contextUsage: live ? liveContextReport(earlier, usage) : usage,
                contextUsageModel: turnModel,
              });
            },
            onCliCompaction: () => {
              if (ended()) return;
              patchSession(key, { compacting: null });
              pushNotice({
                level: "info",
                kind: "compaction",
                message: msg("agent.cli.compacted"),
                retryInS: null,
              });
            },
            onProviderNotice: (notice) => {
              if (ended()) return;
              pushNotice({ ...notice, message: notice.message || noticeWords()[notice.kind] || "" });
            },
            onAgentRequest: (request) => {
              if (ended()) return;
              patchLast((last) => ({ ...last, requests: withRequest(last.requests, request) }));
            },
            onPromptSuggestions: (suggestions) => {
              if (ended()) return;
              patchSession(key, { promptSuggestions: suggestions });
            },
            onGoalUpdate: (goal) => {
              if (ended()) return;
              patchSession(key, { goal });
            },
            onToolPending: ({ tool, index }) => {
              if (ended()) return;
              patchThinking(key, (segments) => closeThinking(segments, Date.now()));
              patchSession(key, {
                statusLabel: waitLabel(
                  formatMsg("auto.features.agent.panel.hooks.use.generalist.agent.template.1", {
                    p1: tool,
                  }),
                ),
              });
              const row = pendingToolCall(tool, pendingSeq++, Date.now());
              if (index !== undefined) pendingRows.set(index, row.id);
              pushToolCall(key, row);
            },
            onToolPendingClear: () => {
              if (ended()) return;
              pendingRows.clear();
              dropPendingRows();
            },
            // The row's card sends the text to the pane's draft tab; `tool_start`
            // then replaces the row and its text with the full arguments (SKY-1059).
            onToolArgsPatch: ({ index, chunk }) => {
              if (ended()) return;
              const id = pendingRows.get(index);
              if (id) appendToolContent(key, id, chunk);
            },
            onToolNames: (names) => {
              // The chat's id comes first. A turn that the server does not save has none, and
              // then only the calls in its messages count.
              const id = sessionsRef.current.get(key)?.conversationId;
              if (id) noteTools(id, names);
            },
            onToolStart: (ev) => {
              if (ended()) return;
              ranTools = true;
              // A tool call ends the current stretch of thinking; reasoning
              // after it opens a new "Thought for" row below the tool.
              patchThinking(key, (segments) => closeThinking(segments, Date.now()));
              patchSession(key, {
                statusLabel: waitLabel(
                  formatMsg("auto.features.agent.panel.hooks.use.generalist.agent.template.1", {
                    p1: ev.tool,
                  }),
                ),
              });
              pushToolCall(key, {
                id: ev.id,
                tool: ev.tool,
                reason: ev.reason,
                status: "running",
                startedAt: Date.now(),
                endedAt: null,
                payload: {
                  arguments: ev.arguments,
                  ...(ev.kind ? { kind: ev.kind } : {}),
                  ...(ev.parentId ? { parentId: ev.parentId } : {}),
                  ...(ev.stoppable !== undefined ? { stoppable: ev.stoppable } : {}),
                  ...(ev.nativeId ? { nativeId: ev.nativeId } : {}),
                },
              });
              if (!replaying) callbacksRef.current.onToolStart?.(ev, eventContext(key));
            },
            onToolEnd: (ev) => {
              if (ended()) return;
              // A stopped subagent ends as a done call that says it stopped, as the saved turn keeps it.
              const asked = stopAskedRef.current.delete(ev.id);
              const stopped = ev.status === "stopped" || asked;
              finishToolCall(key, ev.id, ev.status === "ok" || stopped ? "done" : "error", ev.result, {
                ...(ev.changes ? { changes: ev.changes } : {}),
                ...(ev.exitCode !== undefined ? { exitCode: ev.exitCode } : {}),
                ...(ev.media ? { media: ev.media } : {}),
                ...(ev.background ? { background: true } : {}),
                ...(ev.stoppable === false ? { stoppable: false } : {}),
                ...(ev.outcome ? { outcome: ev.outcome } : {}),
                ...(ev.startFailure ? { startFailure: ev.startFailure } : {}),
                ...(ev.visual ? { visual: ev.visual } : {}),
                ...(stopped ? { stopped: true } : {}),
              });
              // A call that ends can no longer be approved: a stopped subagent ends its waiting call with no
              // resolve event, while the turn goes on.
              patchApprovals(key, (prev) =>
                prev.some((pa) => pa.id === ev.id) ? prev.filter((pa) => pa.id !== ev.id) : prev,
              );
              patchSession(key, {
                statusLabel: waitLabel(msg("auto.features.agent.panel.hooks.use.generalist.agent.literal.1")),
              });
              if (ev.status === "ok") {
                if (OPTIMIZATION_MUTATING_TOOLS.has(ev.tool) && !replaying) {
                  window.dispatchEvent(new Event("optimizations-changed"));
                }
                if (SUBMIT_TOOLS.has(ev.tool)) {
                  rt.persistentExtras = {};
                }
              }
              // On the engine, the stream of Skynet's own tools gives the result to the panel (`followToolCards`).
              if (!replaying && !isEngineTurn(steerKey)) callbacksRef.current.onToolEnd?.(ev, eventContext(key));
            },
            onToolOutput: (ev) => {
              if (ended()) return;
              appendToolOutput(key, ev.id, ev.chunk, ev.skipped);
            },
            onPendingApproval: (ev) => {
              if (ended()) return;
              if (ev.auto_review) markAutoReviewDenied(key, ev.id, true);
              // A CLI can ask several approvals at once; a repeat of one id replaces it.
              patchApprovals(key, (prev) => [...prev.filter((pa) => pa.id !== ev.id), ev]);
              patchSession(key, {
                statusLabel: msg("auto.features.agent.panel.hooks.use.generalist.agent.literal.2"),
              });
            },
            onApprovalResolved: (ev) => {
              if (ended()) return;
              if (ev.approved && ev.scope === "conversation") rt.chatAllowedTools.add(ev.tool);
              // "Approve anyway" runs the call, so it no longer counts as denied.
              patchMessages(key, (prev) => withApprovalResolved(prev, ev));
              patchApprovals(key, (prev) => prev.filter((pa) => pa.id !== ev.id));
              patchSession(key, { statusLabel: waitLabel() });
            },
            onApprovalExpired: (id) => {
              if (ended()) return;
              patchApprovals(key, (prev) => prev.filter((pa) => pa.id !== id));
              patchSession(key, { statusLabel: waitLabel() });
            },
            onSubagentPatch: (patch) => {
              if (ended()) return;
              appendTranscript(key, patch.parentId, patch.kind, patch.chunk, patch.replace);
            },
            onMessagePatch: (chunk, meta) => {
              if (ended()) return;
              // A subagent's text streams into its call's card, not the reply.
              const replace = meta?.replace ?? 0;
              if (meta?.parentId) {
                appendToolOutput(key, meta.parentId, chunk, false, replace);
                return;
              }
              // Commentary is the CLI's progress text; it stays apart from the answer.
              if (meta?.phase === "commentary") {
                patchLast((last) => ({
                  ...last,
                  commentary: cutTail(last.commentary ?? "", replace) + chunk,
                  narration: appendNarration(
                    last.narration ?? [],
                    chunk,
                    last.toolCalls?.length ?? 0,
                    replace,
                  ),
                }));
                return;
              }
              if (rt.replyBuf === "") {
                patchSession(key, {
                  statusLabel: waitLabel(
                    msg("auto.features.agent.panel.hooks.use.generalist.agent.literal.4"),
                  ),
                });
                patchThinking(key, (segments) => closeThinking(segments, Date.now()));
              }
              rt.replyBuf = cutTail(rt.replyBuf, replace) + chunk;
              appendReply(key, chunk, replace);
            },
            onMessageReset: () => {
              if (ended()) return;
              rt.replyBuf = "";
              patchThinking(key, reopenThinking);
              patchMessages(key, (prev) => {
                const last = prev[prev.length - 1];
                if (!last || last.role !== "assistant" || last.content === "") return prev;
                const next = prev.slice();
                next[next.length - 1] = { ...last, content: "" };
                return next;
              });
            },
            onAccountSwitched: (ev) => {
              if (ended()) return;
              // The chat stays on the new account: its picker shows it, and the next message uses it.
              const picks = sessionsRef.current.get(key)?.cliAccounts;
              patchSession(key, { cliAccounts: { ...picks, [ev.provider]: ev.to } });
              callbacksRef.current.onAccountSwitched?.(ev);
            },
            onDone: (result) => {
              if (ended()) return;
              settled = true;
              onTurnEnd?.(null);
              openTailsRef.current.add(controller);
              rt.unsavedEdit = null;
              dropPendingRows();
              patchMessages(key, (prev) =>
                prev.map((message) =>
                  message.toolCalls?.some((row) => row.status === "running")
                    ? { ...message, toolCalls: settleToolCalls(message.toolCalls, Date.now()) }
                    : message,
                ),
              );
              patchSession(key, {
                status: "done",
                savedAt: savedTimeAfter(sessionsRef.current.get(key)?.savedAt ?? null, result),
                statusLabel: "",
                capacityFailures: 0,
                // The stream that would act on an answer is over.
                pendingApprovals: openApprovals(sessionsRef.current.get(key)),
                inputs: endInputs(sessionsRef.current.get(key)?.inputs ?? []),
              });
              patchThinking(key, (segments) => closeThinking(segments, Date.now()));
              patchMessages(key, (prev) => {
                const last = prev[prev.length - 1];
                if (!last || last.role !== "assistant") return prev;
                let reply = result.assistant_message;
                if (replyBeforeSteer !== null) {
                  if (replyBeforeSteer && reply.startsWith(replyBeforeSteer)) {
                    reply = reply.slice(replyBeforeSteer.length).trimStart();
                  }
                  reply = last.content || reply;
                  // Nothing came after the steer: no hollow bubble.
                  if (!reply && !hasWork(last) && !last.commentary && !last.todos) {
                    return prev.slice(0, -1);
                  }
                }
                // The chat does not draw a to-do list call, so a turn with only that would look empty.
                // A reply above a steer already answers.
                const answered =
                  replyBeforeSteer || last.toolCalls?.some((call) => !isTodoTool(call.tool));
                const fallback =
                  last.content ||
                  (answered
                    ? ""
                    : msg("auto.features.agent.panel.hooks.use.generalist.agent.literal.5"));
                const next = prev.slice();
                replyAt = next.length - 1;
                next[replyAt] = {
                  ...last,
                  content: reply || fallback,
                  model: result.model,
                  servedModel: result.served_model,
                  stats: parseTurnStats(result.stats),
                  createdAt: Date.now(),
                };
                return next;
              });
              releaseSlot();
            },
            onTurnStats: (raw) => {
              if (controller.signal.aborted) return;
              const stats = parseTurnStats(raw);
              if (!stats) return;
              patchMessages(key, (prev) => {
                const at = replyAt;
                const reply = at === null ? undefined : prev[at];
                if (at === null || !reply || reply.role !== "assistant") return prev;
                const next = prev.slice();
                next[at] = { ...reply, stats };
                return next;
              });
            },
            onError: (message, code, params) => {
              if (ended()) return;
              if (!begun) return releaseSlot();
              noteTurnRefusal(turnLists, code, params);
              // The text for this code names the account, and the first account has no name.
              const unnamed = code === I18N_KEY.AGENT_CLI_ACCOUNT_SIGNED_OUT && !params?.name;
              patchMessages(key, cutTodos);
              // The server can still hold the stream open for the title.
              settled = true;
              onTurnEnd?.(code ?? "");
              openTailsRef.current.add(controller);
              dropPendingRows();
              patchSession(key, {
                status: "error",
                statusLabel: msg("auto.features.agent.panel.hooks.use.generalist.agent.literal.6"),
                // Known machine codes get a localized message; anything else
                // shows the backend's text as-is.
                error:
                  localModelRefusalMessage(code) ??
                  (code === "context_too_long"
                    ? msg("agent.error.context_too_long")
                    : code === I18N_KEY.BILLING_INSUFFICIENT_FUNDS
                      ? msg("agent.error.insufficient_funds")
                      : code === PROVIDER_QUOTA_ERROR_CODE
                        ? msg("agent.error.provider_quota")
                        : code === CAPACITY_ERROR_CODE
                        ? msg("agent.error.capacity")
                        : code === I18N_KEY.AGENT_CLI_NO_PLAN_MODE
                          ? tI18n(code)
                        : isChatGone(code)
                          ? msg("agent.tool.chat_tab.error.chat_not_found")
                        : code === "model_tools_unsupported"
                          ? // The host's own words name the real cause.
                            `${msg("agent.error.model_tools_unsupported")} ${message}`
                          : ((params && !unnamed && knownErrorCodeMessage(code, params)) || message)),
                errorCode: code ?? null,
                capacityFailures:
                  code === CAPACITY_ERROR_CODE && !ranTools
                    ? (sessionsRef.current.get(key)?.capacityFailures ?? 0) + 1
                    : 0,
                reconnect: null,
                // The stream that would act on the decision is gone.
                pendingApprovals: openApprovals(sessionsRef.current.get(key)),
                inputs: endInputs(sessionsRef.current.get(key)?.inputs ?? []),
                compacting: null,
                // The composer hides the plan chip for this model, so the user could not turn the mode off.
                ...(code === I18N_KEY.AGENT_CLI_NO_PLAN_MODE && { interactionMode: "default" as const }),
              });
              // A retry of a saved message stays that message. Any other refused turn is only here.
              if (code === SCHEDULE_RUNNING_CODE && (!run.regenerate || run.editUserTurn)) {
                // The message keeps its own edit target from here.
                rt.unsavedEdit = null;
                const editOf = run.editUserTurn ?? undefined;
                patchMessages(key, (prev) =>
                  prev.map((m, i) => (i === run.userIndex ? { ...m, unsent: true, editOf, interactionMode: pickedMode } : m)),
                );
              }
              patchThinking(key, (segments) => closeThinking(segments, Date.now()));
              patchMessages(key, (prev) => endSteeredCalls(prev, errorCause(code), Date.now()));
              patchMessages(key, (prev) => {
                const last = prev[prev.length - 1];
                if (!last || last.role !== "assistant") return prev;
                // The server stores a part with only a plan or commentary when a message came before it.
                const kept = replyBeforeSteer !== null && (last.plan || last.commentary);
                if (!last.content && !last.toolCalls?.length && !last.thinkingSegments?.length && !last.todos && !kept) {
                  // Nothing rendered yet — drop the empty assistant placeholder.
                  return prev.slice(0, -1);
                }
                // End any in-flight tool pills so they stop
                // spinning forever when the SSE socket dies mid-tool (e.g.
                // backend restart, network drop). Without this the chip
                // sits at "פועל כעת" indefinitely with no recovery path.
                if (!last.toolCalls?.some(isOpenCall)) return prev;
                const next = prev.slice();
                next[next.length - 1] = {
                  ...last,
                  toolCalls: endToolCalls(
                    last.toolCalls,
                    errorCause(code),
                    Date.now(),
                  ),
                };
                return next;
              });
              releaseSlot();
            },
          },
          source,
        ).finally(() => {
          openTailsRef.current.delete(controller);
          if (titleWait && !unmountedRef.current) {
            callbacksRef.current.onConversationTitleMissed?.(titleWait.id, titleWait.cutTitle);
          }
        });
      });
    },
    [
      appendReply,
      appendToolContent,
      appendToolOutput,
      appendTranscript,
      eventContext,
      finishToolCall,
      getRuntime,
      markAutoReviewDenied,
      patchApprovals,
      patchMessages,
      patchSession,
      patchThinking,
      pushToolCall,
      requestPump,
      steerQueueFor,
      sendLateAnswer,
    ],
  );

  /**
   * Follow the turn that the chat's saved copy names as running, from its first event. Returns false when
   * there is none to follow; the saved chat then shows it when it ends.
   */
  const joinTurn = React.useCallback(
    (key: string, goesOn = false): boolean => {
      const { conversationId, messages = [] } = sessionsRef.current.get(key) ?? {};
      const turnId = conversationId ? runningTurn(conversationId) : null;
      if (!conversationId || !turnId) return false;
      // One read of the chat gives one join.
      noteRunningTurn(conversationId, null);
      const rt = getRuntime(key);
      if (rt.controller || (rt.leftTurn === turnId && !goesOn)) return false;
      if (streamingKeysRef.current.size >= MAX_PARALLEL_STREAMS) return false;
      const at = messageOf(conversationId, turnId, messages);
      // The events go to the end of the chat, so a message after the turn must stay.
      if (at < 0 || messages.slice(at + 1).some((m) => m.role === "user" && !m.steer)) return false;
      const window = chatWindow(messages.slice(0, at + 1));
      startStream(
        key,
        {
          clientTurnId: `turn:${turnId}`,
          pick: pickOf(key),
          message: messages[at]!.content,
          chatHistory: [],
          historyIndices: window.indices.slice(0, -1),
          compactionSummary: null,
          userIndex: at,
          wizardState: snapshotRef.current.wizardState,
          trustMode: snapshotRef.current.trustMode,
          interactionMode: (isEngineChat(conversationId) && sessionsRef.current.get(key)?.interactionMode) || "default",
          regenerate: false,
          editUserTurn: null,
          shownUserTurn: null,
          seen: 0,
          mediaIds: [],
          modelTags: [],
          modelParts: NO_PARTS,
          mediaCards: {},
          workspace: null,
          environmentId: null,
        },
        { turnId, goesOn },
      );
      return true;
    },
    [getRuntime, pickOf, startStream],
  );

  /** Show a chat's saved copy in place of a turn that this tab cannot follow; `rejoin` tries it from its start. */
  const showSaved = React.useCallback(
    (key: string, saved: ConversationDetail, rejoin: boolean) => {
      const session = sessionsRef.current.get(key);
      if (!session) return;
      const running = runningTurn(saved.id);
      getRuntime(key).unsavedEdit = null;
      patchSession(key, {
        conversationId: saved.id,
        savedAt: saved.updatedAt,
        ...(saved.goal !== undefined ? { goal: saved.goal } : {}),
        messages: hideKickoffs(saved.messages),
        status: "idle",
        statusLabel: "",
        error: null,
        errorCode: null,
        reconnect: null,
        pendingApprovals: openApprovals(session),
        inputs: endInputs(session.inputs),
        compacting: null,
      });
      if (session.conversationId === null) {
        callbacksRef.current.onConversationMeta?.(saved.id, saved.title, eventContext(key), saved.updatedAt);
      }
      if (rejoin && joinTurn(key, true)) return;
      // A waiting message must not start a turn next to the one that still runs.
      if (running) steerQueueFor(key).pause();
    },
    [eventContext, getRuntime, joinTurn, patchSession, steerQueueFor],
  );
  React.useEffect(() => {
    showSavedRef.current = showSaved;
  }, [showSaved]);

  // A chat that opens while its turn runs shows that turn live.
  React.useEffect(() => {
    joinTurn(activeKey);
  }, [activeKey, joinTurn]);

  // The pump is idempotent, so the mount-time effect run and
  // identity-change re-runs are harmless no-ops.
  const pumpQueue = React.useCallback(() => {
    while (streamingKeysRef.current.size < MAX_PARALLEL_STREAMS && queueRef.current.length > 0) {
      const key = queueRef.current.shift();
      if (!key) continue;
      const rt = runtimesRef.current.get(key);
      const run = rt?.pendingRun;
      if (!rt || !run || !sessionsRef.current.has(key)) continue;
      rt.pendingRun = null;
      startStream(key, run);
    }
  }, [startStream]);
  React.useEffect(() => {
    pumpQueue();
  }, [pumpTick, pumpQueue]);

  /** Cancel a session's stream or queued turn and free its slot. */
  const abortSession = React.useCallback(
    (key: string) => {
      const rt = runtimesRef.current.get(key);
      if (rt) {
        if (rt.controller)
          endComputerTurn(sessionsRef.current.get(key)?.conversationId, rt.started);
        rt.controller?.abort(USER_STOP);
        rt.controller = null;
        rt.joining = null;
        rt.pendingRun = null;
        rt.afterCompact = null;
        rt.compactAfterTurn = null;
      }
      // An aborted turn sends no tool_end, so its stopped subagents leave the set here.
      for (const call of sessionsRef.current.get(key)?.messages.at(-1)?.toolCalls ?? []) {
        stopAskedRef.current.delete(call.id);
      }
      queueRef.current = queueRef.current.filter((k) => k !== key);
      if (streamingKeysRef.current.delete(key)) requestPump();
    },
    [requestPump],
  );

  // Abort every in-flight stream when the hook unmounts so callbacks can't
  // resume firing into a torn-down React tree (setState-on-unmounted warnings,
  // window-event dispatch from a stale tool-end, etc.).
  React.useEffect(
    () => () => {
      for (const rt of runtimesRef.current.values()) {
        rt.controller?.abort();
        rt.controller = null;
        rt.pendingRun = null;
      }
      for (const tail of openTailsRef.current) tail.abort();
      openTailsRef.current.clear();
      queueRef.current = [];
      streamingKeysRef.current.clear();
      // The panel is gone, and Stop with it, so no chat keeps its computer access.
      for (const chat of openChatsRef.current) endComputerChat(chat);
      openChatsRef.current = new Set();
    },
    [],
  );

  // A chat closes when its session goes: the user deletes it, or leaves it while it is idle.
  React.useEffect(() => {
    const open = new Set<string>();
    for (const { conversationId } of sessions.values()) if (conversationId) open.add(conversationId);
    for (const chat of openChatsRef.current) if (!open.has(chat)) endComputerChat(chat);
    openChatsRef.current = open;
  }, [sessions]);

  /** Whether the chat runs on the web account's side, which has no CLIs. */
  const onWebSide = React.useCallback((key: string) => {
    const savedId = sessionsRef.current.get(key)?.conversationId ?? null;
    const saved = savedId ? parseSourceKey(savedId) : null;
    return (saved ? saved.source : webPicked() ? "hosted" : "local") === "hosted";
  }, []);

  /** False when the chat's model is known to have no plan mode. */
  const canPlan = React.useCallback(
    (key: string) => !onWebSide(key) && hasPlanMode(hostCliTurnModel(modelRef.current)) !== false,
    [onWebSide],
  );

  /** The mode of a message that the user writes now. The composer shows no plan chip for a model without plan mode. */
  const modeOf = React.useCallback(
    (key: string): InteractionMode =>
      sessionsRef.current.get(key)?.interactionMode === "plan" && canPlan(key) ? "plan" : "default",
    [canPlan],
  );

  const requestRun = React.useCallback(
    (
      key: string,
      message: Message,
      history: AgentMessage[],
      wizardStateOverride?: WizardState,
      regenerate = false,
      hidden = false,
      editUserTurn: { text: string; occurrence: number } | null = null,
      compaction: AgentMessage["compaction"] = undefined,
      sentMedia: AgentMessage["media"] = undefined,
      modelTags: AgentMessage["modelTags"] = undefined,
      interactionMode: InteractionMode = modeOf(key),
      clientTurnId: string = newSteerKey(),
    ) => {
      const { text: userMessage, modelParts } = asWritten(message);
      // An edit may take a file out of the message; its original stays out too.
      const media = messageMedia(sentMedia, userMessage);
      // A resend within the same session replaces its own in-flight or queued
      // turn — other sessions' streams are untouched.
      abortSession(key);
      const rt = getRuntime(key);
      const replaced = sessionsRef.current.get(key)?.errorCode === CONNECTION_LOST ? rt.clientTurnId : null;
      // A lost turn can still run on the server, and this message takes its place.
      if (replaced && replaced !== clientTurnId && (regenerate || editUserTurn) && (!isLocalMode() || isEngineTurn(replaced))) {
        void stopTurn(replaced, rt.source, true);
      }
      rt.replyBuf = "";
      rt.unsavedEdit = editUserTurn;
      for (const m of sessionsRef.current.get(key)?.messages ?? []) rt.seen = Math.max(rt.seen, m.id ?? 0);

      const userTurn: AgentMessage = {
        role: "user",
        content: userMessage,
        createdAt: Date.now(),
        ...(hidden ? { hidden } : {}),
        // A resend of the message a compaction is stored on keeps it, as the
        // server does: its summary covers only the turns before this one.
        ...(compaction ? { compaction } : {}),
        ...(media?.length ? { media } : {}),
        ...(modelTags?.length ? { modelTags } : {}),
        ...(modelParts.length ? { modelParts } : {}),
        ...(interactionMode === "plan" ? { interactionMode } : {}),
      };
      // The window is read with the new message, so a compaction on it sends
      // its summary and none of the turns it summarized; then the message goes.
      const sent = chatWindow([...history, userTurn]);
      sent.turns.pop();
      sent.indices.pop();
      // Merge order: snapshot (from wizardCtx if mounted) <- sticky extras
      // (accumulated across turns from panel-side derivations like
      // ``staged_dataset_id``) <- this-turn override. The sticky layer
      // is what survives between turns when there's no wizardCtx writer.
      const { wizardState: snapshotWs, trustMode: tm, workspace: ws0, environmentId: env0 } = snapshotRef.current;
      const ws = {
        ...snapshotWs,
        ...rt.persistentExtras,
        ...(wizardStateOverride ?? {}),
      };
      const pick = pickOf(key);
      const run: PendingRun = {
        clientTurnId,
        pick,
        message: userMessage,
        chatHistory: sent.turns,
        historyIndices: sent.indices,
        compactionSummary: sent.summary,
        userIndex: history.length,
        wizardState: ws,
        trustMode: tm,
        interactionMode,
        regenerate,
        editUserTurn,
        shownUserTurn: regenerate ? editTarget(sessionsRef.current.get(key)?.messages ?? [], history.length) : null,
        seen: rt.seen,
        mediaIds: media?.map((m) => m.id) ?? [],
        modelTags: modelTags ?? [],
        modelParts,
        mediaCards: Object.fromEntries(
          (media ?? []).flatMap((m) => (m.kind === "document" && m.card ? [[m.id, m.card]] : [])),
        ),
        workspace: ws0,
        environmentId: env0,
        mcpServers: snapshotRef.current.mcpServers?.current,
      };

      // The meter showed the old turns and the old model's window: an edit, a retry
      // or another model makes it wrong until the turn reports its own usage.
      const lastModel = [...history].reverse().find((m) => m.role === "assistant")?.model ?? null;
      // A local CLI turn reports the model it ran; with no pick, that is the CLI's first row.
      const usageStays =
        !regenerate &&
        !editUserTurn &&
        (lastModel === pick.model || lastModel === hostCliTurnModel(pick.model));
      commit((draft) => {
        const cur = draft.get(key);
        if (!cur) return;
        draft.set(key, {
          ...cur,
          messages: [...history, userTurn, { role: "assistant", content: "", toolCalls: [] }],
          keyPick: isSavedKeyPick(pick.model) ? pick.model : null,
          error: null,
          errorCode: null,
          reconnect: null,
          pendingApprovals: openApprovals(cur),
          inputs: endInputs(cur.inputs, true),
          promptSuggestions: [],
          compacting: null,
          ...(usageStays ? {} : { contextUsage: null }),
        });
      });

      if (streamingKeysRef.current.size < MAX_PARALLEL_STREAMS) {
        startStream(key, run);
      } else {
        rt.pendingRun = run;
        queueRef.current.push(key);
        patchSession(key, {
          status: "queued",
          statusLabel: msg("agent.parallel.queued"),
        });
      }
    },
    [abortSession, commit, getRuntime, modeOf, patchSession, pickOf, startStream],
  );

  /**
   * Send one new or refused message as its own turn. A refused message at the chat's end goes
   * first, and this one waits in the chat's queue: at its end, or before the rest with `first`.
   * A plan message for a model with no plan mode waits in the queue, first, until the user sends it.
   * A hidden one is not in the tray, so it goes on and fails with the error that the user sees.
   */
  const sendTurn = React.useCallback(
    (key: string, message: Message, turn?: QueuedTurn, first = false, mode?: InteractionMode) => {
      const session = sessionsRef.current.get(key);
      let messages = session?.messages ?? [];
      const refused = messages.at(-1);
      const queue = steerQueueFor(key);
      queue.release(refused?.unsent || session?.status !== "error");
      const waits = refused?.unsent ? refused.interactionMode === "plan" : mode === "plan" && !turn?.hidden;
      if (waits && !canPlan(key)) {
        queue.enqueue(message, turn, first || !refused?.unsent, mode);
        if (refused?.unsent) {
          patchMessages(key, (prev) => prev.slice(0, -1));
          queue.enqueue(messageOfTurn(refused), queuedTurn(refused), true, "plan");
        }
        patchSession(key, { status: "idle", error: null, errorCode: null });
        return;
      }
      if (refused?.unsent) {
        queue.setBusy(true);
        queue.enqueue(message, turn, first, mode);
        messages = messages.slice(0, -1);
        message = messageOfTurn(refused);
        turn = queuedTurn(refused);
        mode = refused.interactionMode;
      }
      // An edit cuts the chat before the message that it replaces, as the server does.
      const target = turn?.editOf;
      const at = target
        ? messages.findIndex((m, i) => {
            if (m.role !== "user" || m.content !== target.text) return false;
            return editTarget(messages, i).occurrence === target.occurrence;
          })
        : -1;
      requestRun(
        key,
        message,
        at < 0 ? messages : messages.slice(0, at),
        turn?.wizardState as WizardState | undefined,
        false,
        turn?.hidden ?? false,
        target ?? null,
        turn?.compaction,
        turn?.media,
        turn?.modelTags,
        mode,
      );
    },
    [canPlan, patchMessages, patchSession, requestRun, steerQueueFor],
  );

  const send = React.useCallback(
    (
      message: Message,
      wizardStateOverride?: WizardState,
      options?: { hidden?: boolean; compactFirst?: boolean } & Pick<AgentMessage, "media" | "modelTags">,
    ): boolean => {
      const trimmed = changed(message, (text) => text.trim());
      if (!asWritten(trimmed).text && !options?.media?.length) return false;
      const key = activeKeyRef.current;
      // A hidden send is the wizard's own turn. In a deleted setup chat it would start a new chat by itself.
      if (options?.hidden && sessionsRef.current.get(key)?.errorCode === CHAT_DELETED) return false;
      // After a reload the wizard asks again for the turn that still runs on the server. This tab joins that one.
      if (options?.hidden && runtimesRef.current.get(key)?.joining === asWritten(trimmed).text) return true;
      if (wizardStateOverride) keepExtras(getRuntime(key), wizardStateOverride);
      // A message sent during a manual /compact waits in the chat's queue and
      // runs as the next turn when the compaction ends (Gilad, 2026-11-12).
      if (sessionsRef.current.get(key)?.compacting?.reason === "manual") {
        // The chat's queue holds text only. A turn with files waits in the
        // composer until the compaction ends, so no file is lost. An original
        // (SKY-735) can stay behind: its file goes as text in the queued turn,
        // and its stored copy goes now, as no message names it.
        // The same holds for a turn that tags models.
        if (options?.modelTags?.length || options?.media?.some((m) => m.kind !== "document")) return false;
        for (const m of options?.media ?? []) void deleteChatMedia(m.id);
        // A hidden send (a wizard Back, a screen kickoff) is not the user's
        // to edit, so it waits on the runtime instead of in the queue.
        if (options?.hidden) {
          getRuntime(key).afterCompact = { message: trimmed, override: wizardStateOverride, mode: modeOf(key) };
          return true;
        }
        const queue = steerQueueFor(key);
        queue.setBusy(true);
        queue.enqueue(trimmed);
        if (carriesPicks(trimmed)) dropLateInputs(key);
        return true;
      }
      const modelTags = moveTags(asWritten(message).text, options?.modelTags, (text) => text.trim());
      const extra = queuedTurn({ ...options, modelTags, wizardState: wizardStateOverride });
      if (options?.compactFirst) {
        // Busy before the turn starts, so the queue holds the message until the compaction ends.
        const queue = steerQueueFor(key);
        queue.setBusy(true);
        queue.enqueue(trimmed, extra, false, modeOf(key));
        sendTurn(key, "/compact");
      } else sendTurn(key, trimmed, extra);
      // The user went on without the late questions; the panel puts their picks in this message.
      // A slash command goes without them, so the cards stay.
      if (!options?.hidden && carriesPicks(trimmed)) dropLateInputs(key);
      return true;
    },
    [dropLateInputs, getRuntime, modeOf, sendTurn, steerQueueFor],
  );

  const editAndResend = React.useCallback(
    (
      messageIndex: number,
      content: Message,
      modelTags: readonly ModelTag[] = [],
      options?: EditOptions,
    ) => {
      const trimmed = changed(content, (text) => text.trim());
      if (!asWritten(trimmed).text && !options?.media?.length) return;
      const key = activeKeyRef.current;
      // T3's rewind refuses a provider with no rollback before it sends anything. The turn runs the
      // model the chip shows, on the chat's side.
      if (!onWebSide(key) && rollbackRefused(hostCliCapabilities(hostCliTurnModel(modelRef.current)), rollsBack?.current)) {
        toast.error(msg("agent.cli.rollback_unavailable"));
        return false;
      }
      const current = sessionsRef.current.get(key)?.messages ?? [];
      const edited = current[messageIndex];
      const tags = moveTags(asWritten(content).text, modelTags, (text) => text.trim());
      if (edited?.unsent) {
        // The server has no copy of it, so the new text goes in its place.
        patchMessages(key, (prev) => prev.slice(0, messageIndex));
        steerQueueFor(key).release(true);
        if (options?.override) keepExtras(getRuntime(key), options.override);
        const { media } = options ?? edited;
        const turn = queuedTurn({ ...edited, hidden: false, media, modelTags: tags, wizardState: options?.override });
        sendTurn(key, trimmed, turn, false, keptMode(edited));
        if (carriesPicks(trimmed)) dropLateInputs(key);
        return;
      }
      const truncated = current.slice(0, messageIndex);
      const { regenerate, editUserTurn } = editMode(
        current,
        messageIndex,
        runtimesRef.current.get(key)?.unsavedEdit ?? null,
      );
      const queue = steerQueueFor(key);
      const refused = current.at(-1);
      if (refused?.unsent) {
        // The edit cuts the chat, so the refused message waits in the queue and goes after the edit.
        queue.release(true);
        queue.setBusy(true);
        queue.enqueue(messageOfTurn(refused), queuedTurn(refused), true, refused.interactionMode);
      } else {
        queue.pause();
        queue.release(false);
      }
      // A chat loaded from history has no runtime until its first turn.
      const rt = getRuntime(key);
      if (options?.override) keepExtras(rt, options.override);
      if (sessionsRef.current.get(key)?.compacting?.reason === "manual") rt.syncCostAfterTurn = "due";
      // The edit replaces the history, not a hidden request (a wizard Back)
      // that waited for the /compact: it runs when the edited turn ends.
      const held = rt.afterCompact ?? null;
      requestRun(
        key,
        trimmed,
        truncated,
        options?.override,
        regenerate,
        false,
        editUserTurn,
        current[messageIndex]?.compaction,
        (options ?? current[messageIndex])?.media,
        tags,
      );
      if (carriesPicks(trimmed)) dropLateInputs(key);
      if (held) rt.afterCompact = held;
    },
    [dropLateInputs, getRuntime, onWebSide, patchMessages, requestRun, sendTurn, steerQueueFor],
  );

  const cutMessages = React.useCallback(
    (chat: { sessionKey: string; conversationId: string | null }, messageIndex: number) => {
      const session =
        sessionsRef.current.get(chat.sessionKey) ??
        [...sessionsRef.current.values()].find(
          (s) => chat.conversationId !== null && s.conversationId === chat.conversationId,
        );
      if (!session || messageIndex >= session.messages.length) return;
      const { key, messages } = session;
      const refused = messages.at(-1);
      if (refused?.unsent && messages.length - 1 > messageIndex) {
        const queue = steerQueueFor(key);
        queue.enqueue(messageOfTurn(refused), queuedTurn(refused), true, refused.interactionMode);
        // Before the queue's microtask: the user edits an earlier message, so nothing goes on its own.
        queue.pause();
      }
      patchMessages(key, (prev) => prev.slice(0, messageIndex));
      patchSession(key, {
        status: "idle",
        statusLabel: "",
        error: null,
        errorCode: null,
        reconnect: null,
        promptSuggestions: [],
        contextUsage: null,
        contextUsageModel: null,
      });
      const rt = runtimesRef.current.get(key);
      if (rt) rt.unsavedEdit = null;
      dropLateInputs(key);
    },
    [dropLateInputs, patchMessages, patchSession, steerQueueFor],
  );

  // Re-run the most recent user turn (used by the error-banner retry button
  // and by the end-of-conversation regenerate action). Truncates back to the
  // user message so we don't re-feed a failed assistant turn into history.
  // A CLI with no rollback (Muse) retries too: the server refuses only when the retry
  // drops a turn that the chat's CLI session holds.
  const retry = React.useCallback((automatic = false, compose?: (message: Message) => Message) => {
    const key = activeKeyRef.current;
    const current = sessionsRef.current.get(key)?.messages ?? [];
    let lastUserIndex = -1;
    for (let i = current.length - 1; i >= 0; i--) {
      // The server's own wake turn holds no words of the user, and the server keeps it out too.
      if (current[i]?.role === "user" && current[i]?.content.trim() !== BACKGROUND_WAKE) {
        lastUserIndex = i;
        break;
      }
    }
    if (lastUserIndex === -1) return;
    const lastUser = current[lastUserIndex];
    if (!lastUser) return;
    const truncated = current.slice(0, lastUserIndex);
    const failed = sessionsRef.current.get(key)?.status === "error";
    if (!lastUser.unsent && failed && keptMode(lastUser) && !canPlan(key)) {
      // The server can hold this message, so it stays in the chat, where the user can edit it.
      toast.error(tI18n(I18N_KEY.AGENT_CLI_NO_PLAN_MODE));
      return;
    }
    // The web app's turn goes on after a lost connection, so a retry takes that turn and starts no second one.
    const lostChat = sessionsRef.current.get(key)?.conversationId;
    const lost =
      failed && (!isLocalMode() || isEngineChat(lostChat)) && sessionsRef.current.get(key)?.errorCode === CONNECTION_LOST
        ? runtimesRef.current.get(key)
        : undefined;
    if (lost?.turnId && lostChat) {
      void loadConversation(lostChat).then(({ detail, missing }) => {
        const now = sessionsRef.current.get(key);
        if (now?.messages !== current || now.status !== "error") return;
        if (detail) showSaved(key, detail, true);
        else if (missing) {
          patchSession(key, { error: msg("agent.tool.chat_tab.error.chat_not_found"), errorCode: CHAT_DELETED });
        } else toast.error(msg("auto.features.agent.panel.lib.stream.literal.1"));
      });
      return;
    }
    // The user can be away when the countdown retries, so waiting messages stay held.
    if (!automatic) steerQueueFor(key).release(true);
    const sent = messageOfTurn(lastUser);
    const carries = !lastUser.hidden && carriesPicks(sent);
    const message = carries && compose ? compose(sent) : sent;
    const modelTags = tagsAfter(sent, lastUser.modelTags, message);
    if (lastUser.unsent) {
      // The server has no copy of it, so it goes as a new one.
      patchMessages(key, () => truncated);
      sendTurn(key, message, queuedTurn({ ...lastUser, modelTags }), false, keptMode(lastUser));
      if (carries) dropLateInputs(key);
      return;
    }
    // The server finds the stored turn by its text, so a retry with added picks names the old text.
    const { regenerate, editUserTurn } = retryMode(
      runtimesRef.current.get(key)?.unsavedEdit ??
        (asWritten(message).text === lastUser.content ? null : editTarget(current, lastUserIndex)),
    );
    requestRun(
      key,
      message,
      truncated,
      undefined,
      regenerate,
      lastUser.hidden ?? false,
      editUserTurn,
      lastUser.compaction,
      lastUser.media,
      modelTags,
      // A new reply to a message that worked is a new choice, so the chat's mode decides there.
      failed ? keptMode(lastUser) : undefined,
      // The server can have the message although no answer came.
      (asWritten(message).text === lastUser.content && lost?.clientTurnId) || undefined,
    );
    if (carries) dropLateInputs(key);
  }, [canPlan, dropLateInputs, patchMessages, patchSession, requestRun, sendTurn, showSaved, steerQueueFor]);

  const stopSession = React.useCallback((key: string) => {
    steerQueueFor(key).pause();
    const wasQueued = sessionsRef.current.get(key)?.status === "queued";
    abortSession(key);
    // The stopped stream can no longer act on an answer.
    const inputs = endInputs(sessionsRef.current.get(key)?.inputs ?? [], true);
    const pendingApprovals = openApprovals(sessionsRef.current.get(key));
    patchSession(key, { status: "idle", statusLabel: "", reconnect: null, compacting: null, pendingApprovals, inputs });
    patchThinking(key, (segments) => closeThinking(segments, Date.now()));
    patchMessages(key, cutTodos);
    patchMessages(key, (prev) => endSteeredCalls(prev, "stopped", Date.now()));
    patchMessages(key, (prev) => {
      const last = prev[prev.length - 1];
      if (!last || last.role !== "assistant" || !last.toolCalls?.length) return prev;
      const next = prev.slice();
      next[next.length - 1] = {
        ...last,
        toolCalls: endToolCalls(last.toolCalls, "stopped", Date.now()),
        ...(last.thinkingSegments
          ? { thinkingSegments: shiftPastDropped(last.toolCalls, last.thinkingSegments) }
          : {}),
        ...(last.narration ? { narration: shiftPastDropped(last.toolCalls, last.narration) } : {}),
      };
      return next;
    });
    if (wasQueued) {
      // Nothing streamed yet — drop the empty assistant placeholder so the
      // transcript doesn't keep a hollow bubble for a turn that never ran.
      patchMessages(key, (prev) => {
        const last = prev[prev.length - 1];
        if (last && last.role === "assistant" && !last.content && !last.toolCalls?.length) {
          return prev.slice(0, -1);
        }
        return prev;
      });
    }
  }, [abortSession, patchMessages, patchSession, patchThinking, steerQueueFor]);

  const stop = React.useCallback(() => stopSession(activeKeyRef.current), [stopSession]);

  // `/compact` streams on the chat's own controller. A send during it waits
  // in the chat's queue (see `send`). An edit still cancels it: the edit
  // rewrites the history that the summary is being written from.
  const compact = React.useCallback(
    (instructions: string, key: string = activeKeyRef.current) => {
      const session = sessionsRef.current.get(key);
      if (!session) return;
      const rt = getRuntime(key);
      // As a message sent during a reply does, a compact waits for the reply to end.
      if (session.status === "streaming" || session.status === "queued") {
        rt.compactAfterTurn = instructions;
        toast.info(msg("agent.pending.queued"));
        return;
      }
      if (session.compacting) return;
      // The CLI compacts its own session, and `/compact` is its command for that.
      if (isEngineChat(session.conversationId)) {
        sendTurn(key, `/compact ${instructions}`.trim());
        return;
      }
      const sent = chatWindow(session.messages);
      if (!sent.turns.some((t, i) => i > 0 && t.role === "user")) {
        toast.info(msg("agent.compact.nothing"));
        return;
      }
      rt.controller?.abort();
      const controller = new AbortController();
      rt.controller = controller;
      rt.started = false;
      // Known limit: this stream is not counted against MAX_PARALLEL_STREAMS.
      // It cannot go into `openTailsRef`, because `startStream` aborts the
      // oldest entry there to free a connection, and that would cancel the
      // user's /compact. On HTTP/1.1, compacts in several chats plus 4 turns
      // can pass the browser's per-host connection cap and stall a request.
      const saved = session.conversationId ? parseSourceKey(session.conversationId) : null;
      const source: ApiSource = saved ? saved.source : webPicked() ? "hosted" : "local";
      const hosted = source === "hosted";
      const startedAt = Date.now();
      patchSession(key, { compacting: { reason: "manual", startedAt }, error: null, errorCode: null });
      const fail = (text: string) => toast.error(text);
      let chatGone = false;
      const compactPick = pickOf(key);
      const [picked, pickedEffort, pickedFast, pickedUltrafast] = [
        compactPick.model,
        compactPick.effort,
        fastRef.current,
        ultrafastRef.current,
      ];
      void localAgentModel(picked, hosted, false, {
        chat: saved?.id ?? null,
        picks: session.cliAccounts,
        folder: localFolderOf(snapshotRef.current.workspace),
      })
        .then((sentModel) =>
          streamCompaction(
            {
              chat_history: sent.turns,
              compaction_summary: sent.summary,
              instructions: instructions.trim() || undefined,
              conversation_id: saved?.id ?? null,
              model: sentModel ?? undefined,
              reasoning_effort:
                localAgentEffort(picked, pickedEffort, sentModel, hosted) ?? undefined,
              fast_mode: turnFastMode(pickedFast, sentModel) || undefined,
              ultrafast_mode: sentFastMode(pickedUltrafast, sentModel) || undefined,
            },
            {
              signal: controller.signal,
              onCompactionStart: ({ summarizedTurns }) => {
                if (controller.signal.aborted) return;
                patchSession(key, { compacting: { reason: "manual", summarizedTurns, startedAt } });
              },
              onCompaction: (raw) => {
                if (controller.signal.aborted) return;
                const entry = parseCompaction(raw);
                if (!entry) return;
                const anchor = compactionAnchor(sent.indices, entry.keptTurns, null);
                patchMessages(key, (prev) => withCompaction(prev, anchor, entry));
                // The compaction's "after" count is a backend estimate, and the ring shows only reported
                // numbers. No model call follows a /compact, so the ring and popover hide until the next report.
                patchSession(key, { contextUsage: null });
              },
              // The backend adds a failed call's cost to the latest saved message too.
              onCompactionError: ({ cents }) => {
                if (cents) patchMessages(key, (prev) => withSideCents(prev, null, cents));
                if (!controller.signal.aborted) fail(msg("agent.compact.failed"));
              },
              onDone: () => {},
              onError: (message, code) => {
                if (controller.signal.aborted) return;
                if (isChatGone(code)) {
                  // As after a failed turn, the error holds the sends that wait. `CHAT_DELETED` also for a
                  // refusal: `not_found` makes a setup chat start again under a new id.
                  chatGone = true;
                  patchSession(key, {
                    status: "error",
                    error: msg("agent.tool.chat_tab.error.chat_not_found"),
                    errorCode: CHAT_DELETED,
                  });
                  return;
                }
                fail(
                  code === "nothing_to_compact"
                    ? msg("agent.compact.nothing")
                    : code === I18N_KEY.BILLING_INSUFFICIENT_FUNDS
                      ? msg("agent.error.insufficient_funds")
                      : code === PROVIDER_QUOTA_ERROR_CODE
                        ? msg("agent.error.provider_quota")
                        : message,
                );
              },
            },
            source,
          ),
        )
        .catch((error) => {
          if (!controller.signal.aborted)
            fail(error instanceof ModelNotSentError ? error.message : msg("agent.compact.failed"));
        })
        .finally(() => {
          // An aborted compact returns first: the held send may belong to a
          // newer compact, and abortSession already dropped this one's.
          if (controller.signal.aborted) return;
          const held = rt.afterCompact;
          rt.afterCompact = null;
          if (rt.controller === controller) rt.controller = null;
          patchSession(key, { compacting: null });
          const now = sessionsRef.current.get(key);
          // The held hidden send runs before the user's queued messages, on
          // purpose: it starts in the same commit that ends the compaction, so
          // the queue sees a busy chat. A wizard Back or a screen kickoff must
          // reach the agent before the replies that the user typed after it.
          if (held && now && !chatGone) sendTurn(key, held.message, queuedTurn({ hidden: true, wizardState: held.override }), false, held.mode);
        });
    },
    [getRuntime, patchMessages, patchSession, pickOf, sendTurn],
  );

  // A stop during a summary call leaves its cost unknown here; the server
  // saves it when the call ends, so `/session` reads the saved copy.
  /** Read the saved cost of a chat; resolves true when the chat took it. */
  const syncCostOf = React.useCallback(
    async (key: string): Promise<boolean> => {
      const id = sessionsRef.current.get(key)?.conversationId;
      if (!id) return false;
      const { detail } = await loadConversation(id);
      const now = sessionsRef.current.get(key);
      if (!detail || !now || now.conversationId !== id || isBusy(now)) return false;
      patchMessages(key, (prev) => withServerCost(prev, detail.messages));
      return true;
    },
    [patchMessages],
  );
  const syncCost = React.useCallback(() => void syncCostOf(activeKeyRef.current), [syncCostOf]);

  // The server saves a summary call that an edit cut off when the call ends;
  // the edit's turn runs first, so its end reads the saved cost.
  React.useEffect(() => {
    for (const [key, session] of sessions) {
      const rt = runtimesRef.current.get(key);
      if (rt?.syncCostAfterTurn !== "due" || isBusy(session)) continue;
      // A failed read stays due, so the chat reads again when it is next idle.
      rt.syncCostAfterTurn = "reading";
      void syncCostOf(key)
        .catch(() => false)
        .then((ok) => {
          if (rt.syncCostAfterTurn === "reading") rt.syncCostAfterTurn = ok ? undefined : "due";
        });
    }
  }, [sessions, syncCostOf]);

  // A hidden send that an edit carried past a cancelled /compact runs when
  // the edited turn ends. A stop or a new run drops it (`abortSession`).
  React.useEffect(() => {
    for (const [key, session] of sessions) {
      const rt = runtimesRef.current.get(key);
      const held = rt?.afterCompact;
      if (!rt || !held || isBusy(session) || session.status === "error") continue;
      rt.afterCompact = null;
      sendTurn(key, held.message, queuedTurn({ hidden: true, wizardState: held.override }), false, held.mode);
    }
  }, [sessions, sendTurn]);

  // A /compact typed during a reply runs when the reply ends, before the messages that wait
  // in the queue. A stop or a new run drops it (`abortSession`).
  React.useEffect(() => {
    for (const key of sessions.keys()) {
      const rt = runtimesRef.current.get(key);
      const session = sessionsRef.current.get(key);
      if (rt?.compactAfterTurn == null || !session || isBusy(session) || session.status === "error") continue;
      const instructions = rt.compactAfterTurn;
      rt.compactAfterTurn = null;
      compact(instructions, key);
    }
  }, [sessions, compact]);

  // A follow-up runs in the chat it was sent from, displayed or not. Ending
  // a turn (done, error, stop) settles its unread steers and lets the chat's
  // queue run its next follow-up.
  React.useEffect(() => {
    for (const [key, queue] of steerQueues) {
      const readMode = () => modeOf(key);
      queue.setSend((message, turn, mode, withoutPlan) => {
        if (!sessionsRef.current.has(key)) return false;
        const blocked = mode === "plan" && !canPlan(key);
        // The message keeps its place and holds the ones behind it, until the user sends one from the tray.
        if (blocked && !withoutPlan && !turn?.hidden) return false;
        sendTurn(key, message, turn, true, blocked && withoutPlan ? "default" : mode);
        return true;
      }, readMode);
      // Read from the ref: a /compact that the effect above just started holds the queue.
      const session = sessionsRef.current.get(key);
      // isBusy holds the queue during a manual /compact too; its end sends the next message.
      const busy = session ? isBusy(session) : false;
      queue.setBusy(busy, session?.status === "error");
    }
  }, [canPlan, modeOf, sessions, steerQueues, sendTurn, activeKey]);

  /**
   * Drop background sessions that are safely re-openable: idle/done ones whose
   * transcript lives on the server (or that are empty). Busy and errored
   * sessions are kept so running work and unseen failures survive switching.
   */
  const pruneInactive = React.useCallback(
    (draft: Map<string, SessionView>, keepKey: string) => {
      for (const [key, session] of draft) {
        if (key === keepKey) continue;
        if (isBusy(session) || session.status === "error") continue;
        if (session.conversationId === null && session.messages.length > 0) continue;
        if (steerQueues.get(key)?.hasPending()) continue;
        // Only this session holds a late question or an answer on its way.
        if (session.inputs.length > 0) continue;
        // Only this session knows that the chat is in plan mode.
        if (session.conversationId !== null && session.interactionMode === "plan") continue;
        // T3 keeps a thread's goal; a reload of a saved chat would lose it. The CLI sends a goal
        // again only when it changes. A chat with no id can never open again, and a cleared goal shows nothing.
        if (session.conversationId !== null && session.goal?.objective.trim()) continue;
        // An account pick lives only here until a turn records it.
        if (Object.keys(session.cliAccounts).length > 0) continue;
        // The server did not answer yet if this tab can follow the chat's running turn.
        if (runtimesRef.current.get(key)?.controller) continue;
        draft.delete(key);
        runtimesRef.current.delete(key);
        dropSteerQueue(key);
      }
    },
    [dropSteerQueue, steerQueues],
  );

  const newSession = React.useCallback(() => {
    const cur = sessionsRef.current.get(activeKeyRef.current);
    if (cur && cur.status === "idle" && cur.messages.length === 0 && cur.conversationId === null) {
      return;
    }
    // An empty chat with an account pick waits for its first message; the pick is its only trace.
    const waiting = [...sessionsRef.current.values()].find(
      (s) =>
        s.status === "idle" &&
        s.messages.length === 0 &&
        s.conversationId === null &&
        Object.keys(s.cliAccounts).length > 0,
    );
    const key = waiting?.key ?? nextKey();
    commit((draft) => {
      if (!waiting) draft.set(key, blankSession(key));
      pruneInactive(draft, key);
    });
    setActive(key);
  }, [commit, nextKey, pruneInactive, setActive]);

  /** Show a chat that has no id yet, such as one whose first turn failed. False when it is gone. */
  const showSession = React.useCallback(
    (key: string): boolean => {
      if (!sessionsRef.current.has(key)) return false;
      commit((draft) => pruneInactive(draft, key));
      setActive(key);
      return true;
    },
    [commit, pruneInactive, setActive],
  );

  const activateConversation = React.useCallback(
    (id: string): boolean => {
      let found: string | null = null;
      for (const [key, session] of sessionsRef.current) {
        if (session.conversationId === id) {
          found = key;
          break;
        }
      }
      if (found === null) return false;
      const key = found;
      commit((draft) => pruneInactive(draft, key));
      setActive(key);
      return true;
    },
    [commit, pruneInactive, setActive],
  );

  const openConversation = React.useCallback(
    (id: string | null, loaded: AgentMessage[], options?: OpenOptions) => {
      const from = options?.moveQueue ? steerQueues.get(activeKeyRef.current) : undefined;
      const moved = from?.drain() ?? [];
      const key = nextKey();
      commit((draft) => {
        draft.set(key, {
          ...blankSession(key),
          conversationId: id,
          savedAt: options?.savedAt ?? null,
          goal: options?.goal ?? null,
          keyPick:
            options?.keyPick ??
            ((options?.moveQueue && draft.get(activeKeyRef.current)?.keyPick) || null),
          messages: loaded,
          cliAccounts: options?.cliAccounts ?? {},
          interactionMode: (options?.moveQueue && draft.get(activeKeyRef.current)?.interactionMode) || "default",
        });
        pruneInactive(draft, key);
      });
      setActive(key);
      if (moved.length === 0) return;
      // Held, as on the old chat, so no follow-up runs ahead of a resent turn.
      const queue = steerQueueFor(key);
      for (const { extra, mode, ...item } of moved)
        queue.enqueue(asMessage({ text: item.text, modelParts: item.modelParts ?? NO_PARTS }), extra, false, mode);
      queue.pause();
    },
    [commit, nextKey, pruneInactive, setActive, steerQueues, steerQueueFor],
  );

  const reloadConversation = React.useCallback(
    async (id: string, read: () => Promise<SavedMessages | null>): Promise<boolean> => {
      const settled = () => {
        const session = [...sessionsRef.current.values()].find((s) => s.conversationId === id);
        if (!session || isBusy(session)) return null;
        // Another error keeps its chat as it is for Retry. This one needs the run's reply before Retry.
        if (session.status === "error" && session.errorCode !== SCHEDULE_RUNNING_CODE) return null;
        return runtimesRef.current.get(session.key)?.unsavedEdit ? null : session;
      };
      for (let before = settled(); before; before = settled()) {
        const loaded = await read();
        if (!loaded) return false;
        const now = settled();
        if (!now) return false;
        // A turn that began and ended during the read is not in this answer, so read again.
        if (now.messages !== before.messages) continue;
        const refused = now.status === "error";
        // After a refusal the saved chat is right: a run comes only after the reply before it is saved.
        const messages =
          (refused ? null : withUnsavedReply(now.messages, loaded.messages)) ??
          withUnsentTurns(now.messages, loaded.messages, refused);
        patchMessages(now.key, () => messages);
        patchSession(now.key, {
          savedAt: loaded.updatedAt,
          ...(loaded.goal !== undefined ? { goal: loaded.goal } : {}),
          keyPick: loaded.keyPick ?? null,
          // The saved chat already holds the refused message, so Retry would send another turn again.
          ...(refused && messages === loaded.messages
            ? { status: "idle", statusLabel: "", error: null, errorCode: null }
            : {}),
        });
        joinTurn(now.key);
        return true;
      }
      return false;
    },
    [joinTurn, patchMessages, patchSession],
  );

  const discardSession = React.useCallback(
    (key: string) => {
      abortSession(key);
      runtimesRef.current.delete(key);
      dropSteerQueue(key);
      const wasActive = activeKeyRef.current === key;
      if (wasActive) {
        const freshKey = nextKey();
        commit((draft) => {
          draft.delete(key);
          draft.set(freshKey, blankSession(freshKey));
        });
        setActive(freshKey);
      } else {
        commit((draft) => {
          draft.delete(key);
        });
      }
    },
    [abortSession, commit, nextKey, setActive, dropSteerQueue],
  );

  const discardConversation = React.useCallback(
    (id: string) => {
      for (const [key, session] of sessionsRef.current) {
        if (session.conversationId === id) {
          discardSession(key);
          return;
        }
      }
    },
    [discardSession],
  );

  const leaveConversation = React.useCallback(
    (id: string) => {
      const session = [...sessionsRef.current.values()].find((s) => s.conversationId === id);
      if (!session) return;
      const { key } = session;
      const rt = runtimesRef.current.get(key);
      // The engine does not have this turn yet, and only this window can still send it.
      if (rt?.pendingRun || (rt && !rt.started && (rt.controller || session.status === "error"))) return;
      // Without `USER_STOP` the turn goes on, and only this window stops to follow it.
      rt?.controller?.abort();
      if (rt) rt.controller = null;
      steerQueues.get(key)?.leave();
      if (streamingKeysRef.current.delete(key)) requestPump();
      // The chat did not close, so the effect above must not end its computer access.
      openChatsRef.current = new Set([...openChatsRef.current].filter((chat) => chat !== id));
      discardSession(key);
    },
    [discardSession, requestPump, steerQueues],
  );

  const discardActive = React.useCallback(() => discardSession(activeKeyRef.current), [discardSession]);

  const active = sessions.get(activeKey) ?? blankSession(activeKey);

  const openedAtRef = React.useRef(0);
  React.useEffect(() => {
    openedAtRef.current = Date.now();
  }, [activeKey]);

  // Skynet's own tools ask on their own stream. Each stream holds a connection, so only the open chat has one.
  const toolChat = isEngineChat(active.conversationId) ? parseSourceKey(active.conversationId!).id : null;
  React.useEffect(() => {
    if (!toolChat) return;
    const key = activeKey;
    const openedAt = openedAtRef.current;
    const endedRows = new Set<string>();
    const showWait = () => {
      const session = sessionsRef.current.get(key);
      if (session?.status !== "streaming") return;
      const asks = session.inputs.some((entry) => entry.state === "open");
      patchSession(key, {
        statusLabel: session.pendingApprovals.length
          ? msg("auto.features.agent.panel.hooks.use.generalist.agent.literal.2")
          : msg(asks ? "agent.input.waiting" : "auto.features.agent.panel.hooks.use.generalist.agent.literal.3"),
      });
    };
    const closeApproval = (id: string) => {
      patchApprovals(key, (prev) => prev.filter((pa) => pa.id !== id));
      showWait();
    };
    return followToolCards(toolChat, {
      onOpenCards: (ids) => {
        const stays = (id: string) => !isToolCard(id) || ids.has(id);
        patchApprovals(key, (prev) => prev.filter((pa) => stays(pa.id)));
        patchInputs(key, (prev) => prev.filter((entry) => stays(entry.request.requestId)));
        showWait();
      },
      onPendingApproval: (ev) => {
        patchApprovals(key, (prev) => [...prev.filter((pa) => pa.id !== ev.id), ev]);
        showWait();
      },
      onApprovalResolved: (ev) => {
        if (ev.approved && ev.scope === "conversation") getRuntime(key).chatAllowedTools.add(ev.tool);
        closeApproval(ev.id);
      },
      onApprovalExpired: closeApproval,
      onUserInputRequest: (ev) => {
        // An answer that is on its way keeps its state when the stream gives the question again.
        patchInputs(key, (prev) =>
          prev.some((entry) => entry.request.requestId === ev.requestId)
            ? prev
            : [...prev, { request: ev, state: "open" }],
        );
        showWait();
      },
      onUserInputResolved: (requestId) => {
        patchInputs(key, (prev) => prev.filter((entry) => entry.request.requestId !== requestId));
        showWait();
      },
      onToolEnd: (ev, at) => {
        const context = eventContext(key);
        // The engine gives its row of the call another id, and the row ends after this event. Two calls of one
        // tool can run together and end in any order, so the CLI's id of the call tells them apart. Without that id
        // on both sides, the end takes the first row that no other end took.
        const rows = (sessionsRef.current.get(key)?.messages ?? [])
          .flatMap((message) => message.toolCalls ?? [])
          .filter((call) => call.tool === ev.tool && call.status === "running" && !endedRows.has(call.id));
        const row =
          rows.find((call) => ev.nativeId && call.payload?.nativeId === ev.nativeId) ??
          rows.find((call) => !ev.nativeId || !call.payload?.nativeId);
        if (row) endedRows.add(row.id);
        callbacksRef.current.onToolEnd?.(
          { ...ev, id: row?.id ?? ev.id },
          // A call that ended while the user was in another chat must not move the screen now.
          { ...context, isActive: context.isActive && at >= openedAt },
        );
      },
    });
  }, [activeKey, eventContext, getRuntime, patchApprovals, patchInputs, patchSession, toolChat]);

  const activeSteerQueue = steerQueueFor(activeKey);
  const steerSnapshot = React.useSyncExternalStore(
    activeSteerQueue.subscribe,
    activeSteerQueue.getSnapshot,
    activeSteerQueue.getSnapshot,
  );
  const midTurn = React.useMemo((): MidTurnQueue => {
    const bound = midTurnOf(() => activeSteerQueue, steerSnapshot);
    // The text goes back to the composer, so its plan mode goes on again: without it, a request
    // for a plan could change files.
    const back = (message: Message | null, item?: PendingMessage) => {
      if (message !== null && item?.mode === "plan") patchSession(activeKey, { interactionMode: "plan" });
      return message;
    };
    return {
      ...bound,
      edit: async (id) => {
        const item = [...steerSnapshot.queued, ...steerSnapshot.steering].find((entry) => entry.id === id);
        return back(await bound.edit(id), item);
      },
      recallLast: () => back(bound.recallLast(), steerSnapshot.queued.at(-1)),
    };
  }, [activeKey, activeSteerQueue, patchSession, steerSnapshot]);

  /** Send an approval answer; false when it did not arrive and the card is back. */
  const sendApproval = React.useCallback(
    async (callId: string, approved: boolean, choice?: ApprovalChoice) => {
      const key = activeKeyRef.current;
      const pa = sessionsRef.current.get(key)?.pendingApprovals.find((p) => p.id === callId);
      if (!pa) return true;
      const ofTool = isToolCard(callId);
      patchApprovals(key, (prev) => prev.filter((p) => p.id !== callId));
      const runtime = runtimesRef.current.get(key);
      const source = runtime?.source ?? "local";
      const turn = runtime?.controller;
      const resolved = await confirmGeneralistApproval(pa.id, approved, source, choice);
      if (!resolved) {
        // The confirm never reached the stream's process (network blip or a
        // different replica) — silently dropping it leaves the tool hanging
        // with no feedback. Restore the card so the user can retry, while the same turn still runs.
        const session = sessionsRef.current.get(key);
        const waits = ofTool
          ? isToolCard(callId)
          : session && isBusy(session) && turn && runtimesRef.current.get(key)?.controller === turn;
        if (!waits) return true;
        patchApprovals(key, (prev) => (prev.some((p) => p.id === pa.id) ? prev : [...prev, pa]));
      }
      return resolved;
    },
    [patchApprovals],
  );

  const confirmApproval = React.useCallback(
    async (callId: string, approved: boolean, choice?: ApprovalChoice) => {
      if (!(await sendApproval(callId, approved, choice))) toast.error(msg("agent.approval.confirm_failed"));
    },
    [sendApproval],
  );

  const cancelApproval = React.useCallback(
    async (callId: string) => {
      // The user may switch chats while the decline is in flight; stop the approval's own chat.
      const key = activeKeyRef.current;
      // A turn that ended while the decline was in flight may have let the next queued turn start.
      const turn = runtimesRef.current.get(key)?.controller;
      const sent = await sendApproval(callId, false, { scope: "cancel" });
      // The stop clears a card that a failed decline brought back, so only a card that stays asks for a retry.
      if (turn && runtimesRef.current.get(key)?.controller === turn) stopSession(key);
      else if (!sent) toast.error(msg("agent.approval.confirm_failed"));
    },
    [sendApproval, stopSession],
  );

  // Work that a call left running outlives its turn, so its stop never stops a turn.
  const stopBackgroundCall = React.useCallback(
    async (callId: string) => {
      const key = activeKeyRef.current;
      const session = sessionsRef.current.get(key);
      if (!session?.conversationId || !leftRunning(session.messages).includes(callId)) return;
      const { source, id } = parseSourceKey(session.conversationId);
      const outcome = await stopCliSubagent(callId, source, id);
      if (outcome === "cancelled") {
        const end = { id: callId, backgroundEnd: "cancelled", backgroundEndedAt: Date.now(), backgroundReason: "user" };
        // The turn's own event can bring the end, with its output, before the stop answers.
        patchMessages(key, (prev) =>
          prev.some((m) => m.toolCalls?.some((c) => c.id === callId && c.payload?.backgroundEnd))
            ? prev
            : withBackgroundEnd(prev, end),
        );
        return;
      }
      // The work can be over although this tab did not get its end, so the row takes the saved one.
      const { detail } = await loadConversation(session.conversationId);
      const saved = detail?.messages.flatMap((m) => m.toolCalls ?? []).find((c) => c.id === callId)?.payload;
      if (typeof saved?.backgroundEnd === "string") {
        const end = { ...saved, id: callId, backgroundEnd: saved.backgroundEnd };
        patchMessages(key, (prev) => withBackgroundEnd(prev, end));
      } else if (outcome !== "ended") toast.error(msg("agent.background.stop_failed"));
    },
    [patchMessages],
  );

  const stopSubagent = React.useCallback(
    async (callId: string) => {
      const key = activeKeyRef.current;
      const last = sessionsRef.current.get(key)?.messages.at(-1);
      if (!last?.toolCalls?.some((c) => c.id === callId && c.status === "running")) {
        await stopBackgroundCall(callId);
        return;
      }
      const source = runtimesRef.current.get(key)?.source ?? "local";
      const turn = runtimesRef.current.get(key)?.controller;
      const outcome = await stopCliSubagent(callId, source);
      if (outcome === "cancelled") {
        // Only a confirmed stop marks the row stopped, as the saved turn does. A local CLI often
        // ends the stopped call as done or failed before the stop answers.
        // The turn may have ended meanwhile, so the call is looked up in every message. An ended
        // call keeps its end time, as the saved turn does.
        const call = sessionsRef.current
          .get(key)
          ?.messages.flatMap((m) => m.toolCalls ?? [])
          .find((c) => c.id === callId);
        if (call?.status === "running") stopAskedRef.current.add(callId);
        else if (call) {
          patchMessages(key, (prev) =>
            prev.map((m) =>
              m.toolCalls?.some((c) => c.id === callId)
                ? {
                    ...m,
                    toolCalls: m.toolCalls.map((c) =>
                      c.id === callId ? { ...c, status: "done", payload: { ...c.payload, stopped: true } } : c,
                    ),
                  }
                : m,
            ),
          );
        }
        return;
      }
      // The user asked to stop that work; if the CLI did not, stopping the turn still does, unless
      // that turn ended and a next queued turn runs now. A subagent that already ended keeps its status.
      if (outcome === "failed" && runtimesRef.current.get(key)?.controller === turn) stopSession(key);
    },
    [patchMessages, stopBackgroundCall, stopSession],
  );

  const stopAllSubagents = React.useCallback(async () => {
    const key = activeKeyRef.current;
    const session = sessionsRef.current.get(key);
    const messages = session?.messages ?? [];
    const calls = new Map(messages.flatMap((m) => m.toolCalls ?? []).map((c) => [c.id, c]));
    // A command says only when it cannot stop alone. A subagent says it either way; an older stored one
    // says nothing, so a stop is tried when it works on after its reply.
    const alone = (id: string) => {
      const call = calls.get(id);
      const stoppable = call?.payload?.stoppable;
      return call?.payload?.kind === "subagent" ? (stoppable ?? worksInBackground(call)) === true : stoppable !== false;
    };
    const running = listSubagents(messages.slice(-1))
      .filter((s) => s.call.status === "running")
      .map((s) => s.call.id);
    const left = leftRunning(messages);
    // Only the end of the reply stops work in it that has no stop of its own.
    const endsReply =
      session !== undefined && isBusy(session) && ![...running, ...leftRunning(messages.slice(-1))].every(alone);
    if (endsReply) stopSession(key);
    // In parallel: a CLI can take seconds to confirm each stop.
    const ids = endsReply ? left : [...running, ...left];
    await Promise.all(ids.filter(alone).map((id) => stopSubagent(id)));
  }, [stopSession, stopSubagent]);

  const answerInput = React.useCallback(
    async (
      requestId: string,
      answers: Record<string, Message[]>,
      attachments: Record<string, string[]> = {},
    ) => {
      const entryIn = (session: SessionView | undefined) =>
        session?.inputs.find((entry) => entry.request.requestId === requestId);
      // Not the shown chat: a card sends its pick also as the user leaves its chat.
      const key = [...sessionsRef.current].find(([, session]) => entryIn(session))?.[0];
      const asked = key === undefined ? undefined : entryIn(sessionsRef.current.get(key));
      if (key === undefined || !asked || asked.state === "sending") return false;
      const patchEntry = (patch: Partial<InputEntry> | null) =>
        patchInputs(key, (inputs) =>
          inputs.flatMap((entry) =>
            entry.request.requestId !== requestId ? [entry] : patch ? [{ ...entry, ...patch }] : [],
          ),
        );
      patchEntry({ state: "sending", expired: asked.state === "late" });
      const runtime = runtimesRef.current.get(key);
      const turn = runtime?.controller;
      // Also for a late question: only the server knows if an earlier try arrived.
      const values = Object.entries(answers).map(([id, list]) => {
        for (const value of list) if (typeof value !== "string") mixedAnswersRef.current.set(value.text, value);
        return [id, list.map((value) => asWritten(value).text)] as const;
      });
      const outcome = await submitUserInput(
        requestId,
        Object.fromEntries(values),
        runtime?.source ?? "local",
        attachments,
      );
      const entry = entryIn(sessionsRef.current.get(key));
      // The CLI's own event can tell first that the answer arrived.
      if (outcome === "sent" || !entry) {
        patchEntry(null);
        return true;
      }
      const stopped = asked.state === "open" && turn?.signal.aborted;
      if (outcome === "gone" && !stopped) {
        patchEntry(null);
        // A message carries no answer's files, so a question that only files answered drops out of it.
        const files = Object.keys(attachments);
        const worded = entry.request.questions.filter(({ id }) => answers[id]?.length || !files.includes(id));
        const sent = sendLateAnswer(key, worded, answers);
        if (files.length) toast.error(msg("agent.input.files_not_sent"));
        else if (!sent) toast.error(msg("agent.input.submit_failed"));
        // The late card already says so.
        else if (asked.state === "open") toast.info(msg("agent.input.sent_as_message"));
        return true;
      }
      // Nobody knows if the answer arrived, or the user stopped the turn: it must not start a new turn on its own.
      patchEntry({ state: entry.expired || outcome === "gone" ? "late" : "open" });
      toast.error(msg("agent.input.submit_failed"));
      return false;
    },
    [patchInputs, sendLateAnswer],
  );

  const busyConversationIds = React.useMemo(() => {
    const out = new Set<string>();
    for (const session of sessions.values()) {
      if (isBusy(session) && session.conversationId) out.add(session.conversationId);
    }
    return out;
  }, [sessions]);

  const waitingConversationIds = React.useMemo(() => {
    const out = new Set<string>();
    for (const session of sessions.values()) {
      const waits =
        session.pendingApprovals.length > 0 ||
        session.inputs.some((entry) => entry.state === "open" || (entry.state === "late" && !isBusy(session))) ||
        (!isBusy(session) && askedQuestions(session.messages) !== null);
      if (waits && session.conversationId) out.add(session.conversationId);
    }
    return out;
  }, [sessions]);

  // Claude Desktop starts a draft's CLI as soon as the new chat opens, and again when a pick
  // changes, so the first message skips the CLI's start-up. The server keeps one such CLI.
  const draft = isLocalMode() && !active.conversationId && active.messages.length === 0;
  const cliAccounts = active.cliAccounts;
  const draftFolder = localFolderOf(workspace);
  React.useEffect(() => {
    if (!draft) return;
    let current = true;
    const own = { chat: null, picks: cliAccounts, folder: draftFolder };
    // With no known model there is nothing to start early; the send says why.
    void localAgentModel(model, false, false, own).catch(() => null).then((sent) => {
      // The local chat engine starts its CLIs by itself.
      if (!current || !sent || !hostCliCapabilities(sent) || onEngine("local", null, sent)) return;
      void prewarmHostCli({
        model: sent,
        trust_mode: supportedChatMode(trustMode, hostCliChatModes(sent)),
        reasoning_effort: localAgentEffort(model, reasoningEffort, sent) ?? undefined,
        fast_mode: turnFastMode(fastMode, sent) || undefined,
        code_mode: readPref("agentCodeMode") || undefined,
        prompt_suggestions: readDevicePrefs().suggestions,
        cli_account: pickedCliAccount(cliAccounts, sent),
      });
    });
    return () => {
      current = false;
    };
  }, [draft, model, reasoningEffort, fastMode, trustMode, cliAccounts, draftFolder]);

  const backgroundBusyCount = React.useMemo(() => {
    let count = 0;
    for (const [key, session] of sessions) {
      if (key !== activeKey && isBusy(session)) count++;
    }
    return count;
  }, [sessions, activeKey]);

  const waitingRequests = React.useMemo(
    () =>
      [...sessions].flatMap(([key, session]) =>
        [
          ...session.pendingApprovals.map((approval) => approval.id),
          ...session.inputs.filter((entry) => entry.state === "open").map((entry) => entry.request.requestId),
        ].map((id) => ({ id, shown: key === activeKey })),
      ),
    [sessions, activeKey],
  );

  // A chat off screen whose first turn failed before the server gave it an id, so no list has it.
  const lostStarts = React.useMemo(
    () =>
      [...sessions.values()]
        .filter((s) => s.key !== activeKey && s.status === "error" && !s.conversationId && s.messages.length > 0)
        .map((s) => s.key),
    [sessions, activeKey],
  );

  const pendingInputs = React.useMemo(() => requestsIn(active.inputs, "open"), [active.inputs]);
  const lateInputs = React.useMemo(() => requestsIn(active.inputs, "late"), [active.inputs]);
  const closeLateInputs = React.useCallback(() => dropLateInputs(activeKeyRef.current), [dropLateInputs]);

  return {
    status: active.status,
    statusLabel: active.statusLabel,
    messages: active.messages,
    error: active.error,
    errorCode: active.errorCode,
    capacityFailures: active.capacityFailures,
    reconnect: active.reconnect,
    pendingApprovals: active.pendingApprovals,
    pendingInputs,
    lateInputs,
    closeLateInputs,
    // Another model's window and tokens say nothing about the chip's model.
    contextUsage: active.contextUsageModel === model ? active.contextUsage : null,
    turnModel: active.turnModel,
    promptSuggestions: active.promptSuggestions,
    goal: active.goal,
    conversationId: active.conversationId,
    savedAt: active.savedAt,
    // Stays the same when a new chat gets its id from its first turn.
    sessionKey: activeKey,
    model,
    setModel,
    reasoningEffort,
    setReasoningEffort,
    fastMode,
    setFastMode,
    ultrafastMode,
    setUltrafastMode,
    interactionMode: active.interactionMode,
    setInteractionMode,
    cliAccounts,
    setCliAccount,
    answerInput,
    send,
    midTurn,
    editAndResend,
    cutMessages,
    retry,
    stop,
    confirmApproval,
    cancelApproval,
    stopSubagent,
    stopAllSubagents,
    newSession,
    showSession,
    lostStarts,
    activateConversation,
    openConversation,
    reloadConversation,
    discardConversation,
    leaveConversation,
    discardActive,
    busyConversationIds,
    waitingConversationIds,
    backgroundBusyCount,
    waitingRequests,
    compacting: active.compacting,
    compact,
    syncCost,
  };
}
