// CRUD client for persisted agent conversations. Backs the history drawer.
//
// The conversation/messages persistence is best-effort on the server: a 401 or
// 5xx must not break the panel — the panel falls back to ephemeral mode and
// the user can keep talking. So every helper here returns a typed value on
// success and ``null`` on any failure, and the caller decides whether the
// missing data is fatal (drawer empty) or silent (no-op).

import { EngineError, forkEngineChat, type EngineForkInput } from "@/features/local-engine";
import {
  copyReadMarks,
  deleteEngineChat,
  engineChatResumed,
  engineSummary,
  followEngineChats,
  holdEngineChatMark,
  isKnownEngineChat,
  knownEngineChat,
  knownEngineChats,
  linkEngineChats,
  mergeEngineChats,
  noteEngineChat,
  patchEngineChat,
  planRewind,
  readEngineChat,
  regenerateEngineTitle,
  runRewind,
  searchEngineChats,
  setEngineChatUnread,
  turnAfter,
  type RewindPlan,
} from "@/features/local-engine/chats";
import type { ChatIssue, ChatPull, ChatSummary } from "@/features/local-engine/types";
import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";
import { parseMessageTime } from "@/shared/ui/agent/message-time";
import { parseTurnStats } from "@/shared/ui/agent/turn-stats";
import type { NarrationPart } from "@/shared/lib/narration";
import { storedTags } from "@/shared/ui/agent/tagged-content";
import { parseThinkingRows } from "@/shared/lib/thinking-segments";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { msg } from "@/shared/lib/messages";
import { pairedMay } from "@/shared/lib/paired-may";
import { apiUrl, fetchWithAuthRetry, hostedRunsAvailable, webPicked } from "@/shared/lib/api";
import { closePopOut } from "@/features/pop-out/bridge";
import { parseSourceKey, sourceKey } from "@/shared/lib/api-route";
import type { ApiSource } from "@/shared/lib/api-route";
import {
  parseExtras,
  parseWorkspace,
  rawWorkspace,
  withExtras,
  type ChatWorkspace,
  type RawExtraRepository,
} from "./chat-workspace";
import { parseCompaction } from "./compaction";
import { forgetChatDraft } from "./composer-drafts";
import { computerBridge, endComputerChat } from "./computer-state";
import { noticeWords } from "./notice-words";
import { beginPaneTabsSave, notePaneTabs, paneTabsLoadMark } from "./pane-tabs-api";
import { noteGuestChat } from "./guest-chats";
import { engineRows } from "./engine-history";
import { engineMedia } from "./engine-media";
import { hideKickoffs } from "./screen-agent";
import { noteTools } from "./known-tools";
import { parseStartSteps } from "./start-steps";
import { parseStoredMedia } from "./stored-media";
import { parseStoredModelParts, parseStoredModelTags } from "./stored-model-tags";
import { noteRunningTurn, storedNotices, storedRequests, storedTodos } from "./stream-events";
import type { GoalUpdate } from "./types";

// Resolve lazily — a module-load const races the injected window.__APP_ENV__
// and freezes the build-time localhost fallback. See shared/lib/api.ts.
const apiBase = () => getRuntimeEnv().apiUrl;

/** Sent with a chat id just before the sidebar deletes a chat, so the panel stops and drops its live session. */
export const CONVERSATION_DELETED_EVENT = "skynet:conversation-deleted";

export interface ConversationSummary {
  id: string;
  title: string;
  pinned: boolean;
  archivedAt: string | null;
  createdAt: string;
  updatedAt: string;
  preview: string | null;
  /** The repository or folder the chat works in; null when it has none, absent when not read yet. */
  workspace?: ChatWorkspace | null;
  /** The environment the chat's sandbox uses; null for the default one, absent when not read yet. */
  environmentId?: string | null;
  /** What the chat's latest turn does now, on any tab or device; absent on a row the client made. */
  activity?: ConversationActivity;
  /** The pull request that an engine chat links to now; absent on other chats. */
  pull?: ChatPull | null;
  /** The address of the pull request of an engine chat's branch; absent when the chat links to one. */
  branchPull?: string;
  /** The issues that an engine chat links to; absent when it has none. */
  issues?: readonly ChatIssue[];
  /** How many terminals of an engine chat run a program now; absent when none do. */
  runningTerminals?: number;
  /** How many subagents of an engine chat run now; absent when none do. */
  runningSubagents?: number;
  /** The engine's account that an engine chat runs on; absent on other chats. */
  account?: string;
  /** The accounts that an engine chat ran on before, the oldest first; absent when there are none. */
  earlierAccounts?: readonly string[];
  /** When the user last read the chat, on any device; null when never, absent when not read yet. */
  lastSeenAt?: string | null;
  /** How many commands and CLI tasks still run after their tool call; absent when none do. */
  backgroundRunning?: number;
  /** The chat has a loop or a schedule: it runs by itself, or its last run needs the user. */
  schedule?: "active" | "needs_user";
  /** Changes with each step of the running turn's sandbox start; null when no sandbox starts in it. */
  startMark?: string | null;
  /** The chat this one was forked from; null when it is no fork, absent when not read yet. */
  forkedFrom?: ForkSource | null;
}

export interface ForkSource {
  /** Null when the source is gone or is not the reader's. */
  id: string | null;
  title: string;
  /** How many user turns, from the start, came from the source. */
  userTurns: number;
}

export type ConversationActivity = "idle" | "working" | "waiting";

export interface ConversationDetail extends ConversationSummary {
  messages: AgentMessage[];
  /** The saved-key model that the last reply ran on, when the reader sent that turn; else null. */
  keyPick: string | null;
  /** The goal that a local CLI works on, when the chat runs on the engine. */
  goal?: GoalUpdate | null;
}

interface RawSummary {
  id: string;
  title: string;
  pinned: boolean;
  archived_at: string | null;
  created_at: string;
  updated_at: string;
  preview?: string | null;
  workspace?: unknown;
  environment_id?: string | null;
  extra_repositories?: unknown;
  activity?: unknown;
  last_seen_at?: string | null;
  background_running?: number;
  schedule?: unknown;
  start_mark?: string | null;
  forked_from?: unknown;
}

interface RawMessage {
  start_steps?: unknown;
  role: string;
  content: string;
  tool_calls?: Array<Record<string, unknown>> | null;
  model?: string | null;
  served_model?: string | null;
  stats?: Record<string, unknown> | null;
  plan?: string | null;
  proposed_plan?: boolean | null;
  thinking?: unknown;
  notices?: unknown;
  commentary?: string | null;
  narration?: unknown;
  todos?: unknown;
  requests?: unknown;
  compaction?: unknown;
  side_cents?: number | null;
  media?: unknown;
  model_tags?: unknown;
  scheduled?: { title?: unknown } | null;
  steer?: boolean | null;
  model_parts?: unknown;
  id?: number | null;
  created_at: string;
}

interface RawDetail extends RawSummary {
  owned?: unknown;
  /** The turn that runs now; null when none runs or the reader does not own the chat. */
  turn_id?: string | null;
  own_key_model?: string | null;
  messages: RawMessage[];
  tool_names?: string[];
}

/** Read a chat's messages, and note the tools that its text names and the turn that runs. */
function readMessages(raw: RawDetail, source: ApiSource = "local"): AgentMessage[] {
  noteTools(sourceKey(source, raw.id), raw.tool_names ?? []);
  noteRunningTurn(sourceKey(source, raw.id), raw.turn_id ?? null);
  return toMessages(raw.messages);
}

function parseForkSource(raw: unknown, source: ApiSource): ForkSource | null {
  if (!raw || typeof raw !== "object") return null;
  const { id, title, user_turns: userTurns } = raw as Record<string, unknown>;
  if (typeof title !== "string" || !Number.isInteger(userTurns)) return null;
  return {
    id: typeof id === "string" && id ? sourceKey(source, id) : null,
    title,
    userTurns: userTurns as number,
  };
}

/** Map a server conversation row to the app's shape; exported for its unit test. */
export function toSummary(raw: RawSummary, source: ApiSource = "local"): ConversationSummary {
  return {
    id: sourceKey(source, raw.id),
    title: raw.title,
    pinned: Boolean(raw.pinned),
    archivedAt: raw.archived_at,
    createdAt: raw.created_at,
    updatedAt: raw.updated_at,
    preview: raw.preview ?? null,
    workspace: withExtras(parseWorkspace(raw.workspace), parseExtras(raw.extra_repositories)),
    ...(raw.environment_id !== undefined ? { environmentId: raw.environment_id } : {}),
    ...(raw.activity === "working" || raw.activity === "waiting" || raw.activity === "idle"
      ? { activity: raw.activity }
      : {}),
    ...(raw.last_seen_at !== undefined ? { lastSeenAt: raw.last_seen_at } : {}),
    ...(raw.background_running ? { backgroundRunning: raw.background_running } : {}),
    ...(raw.schedule === "active" || raw.schedule === "needs_user"
      ? { schedule: raw.schedule }
      : {}),
    startMark: raw.start_mark ?? null,
    ...(raw.forked_from !== undefined
      ? { forkedFrom: parseForkSource(raw.forked_from, source) }
      : {}),
  };
}

function toMessage(raw: RawMessage): AgentMessage {
  const toolCalls = Array.isArray(raw.tool_calls)
    ? raw.tool_calls.map(rawToToolCall).filter((tc): tc is AgentToolCall => tc !== null)
    : undefined;
  const role: AgentMessage["role"] = raw.role === "assistant" ? "assistant" : "user";
  const compaction = parseCompaction(raw.compaction);
  const media = role === "user" ? parseStoredMedia(raw.media) : undefined;
  const modelTags =
    role === "user" ? storedTags(raw.content, parseStoredModelTags(raw.model_tags)) : [];
  const modelParts = role === "user" ? parseStoredModelParts(raw.content, raw.model_parts) : undefined;
  const notices = storedNotices(raw.notices, noticeWords());
  const todos = storedTodos(raw.todos);
  const requests = storedRequests(raw.requests);
  const narration = Array.isArray(raw.narration)
    ? raw.narration.filter(
        (p): p is NarrationPart =>
          typeof p?.text === "string" && Number.isInteger(p?.toolsBefore) && p.toolsBefore >= 0,
      )
    : [];
  return {
    role,
    content: raw.content,
    toolCalls: toolCalls && toolCalls.length > 0 ? toolCalls : undefined,
    model: raw.model ?? undefined,
    servedModel: raw.served_model ?? undefined,
    stats: parseTurnStats(raw.stats),
    plan: typeof raw.plan === "string" && raw.plan.trim() ? raw.plan : undefined,
    ...(raw.proposed_plan === true ? { proposedPlan: true } : {}),
    thinkingSegments: parseThinkingRows(raw.thinking),
    ...(notices ? { notices } : {}),
    ...(typeof raw.commentary === "string" && raw.commentary ? { commentary: raw.commentary } : {}),
    ...(narration.length ? { narration } : {}),
    ...(todos ? { todos } : {}),
    ...(requests ? { requests } : {}),
    createdAt: parseMessageTime(raw.created_at),
    ...(compaction ? { compaction } : {}),
    ...(media ? { media } : {}),
    ...(modelTags.length ? { modelTags } : {}),
    ...(modelParts ? { modelParts } : {}),
    ...(role === "user" && typeof raw.scheduled?.title === "string"
      ? { scheduled: { title: raw.scheduled.title } }
      : {}),
    ...(raw.steer === true ? { steer: true } : {}),
    ...(typeof raw.id === "number" ? { id: raw.id } : {}),
    ...(typeof raw.side_cents === "number" && raw.side_cents > 0 ? { sideCents: raw.side_cents } : {}),
  };
}

/**
 * Map the saved rows. The server keeps the sandbox start on the user row, as no reply is saved
 * while it runs or after it fails; the chat shows it on the reply, so a turn without one gets an empty reply.
 */
export function toMessages(rows: RawMessage[]): AgentMessage[] {
  const messages: AgentMessage[] = [];
  let startSteps: AgentMessage["startSteps"];
  for (const row of rows) {
    const message = toMessage(row);
    if (startSteps && message.role === "assistant") {
      messages.push({ ...message, startSteps });
    } else {
      if (startSteps) messages.push({ role: "assistant", content: "", startSteps });
      messages.push(message);
    }
    const saved = message.role === "user" ? parseStartSteps(row.start_steps) : [];
    startSteps = saved.length ? saved : undefined;
  }
  if (startSteps) messages.push({ role: "assistant", content: "", startSteps });
  return messages;
}

// Tool-call payloads are stored as the same JSON shape the frontend keeps in
// React state. We still defensively coerce because untrusted JSON can carry
// anything — drop entries that lack the minimum keys instead of trusting them.
function rawToToolCall(raw: Record<string, unknown>): AgentToolCall | null {
  if (typeof raw.id !== "string" || typeof raw.tool !== "string") return null;
  const status = raw.status === "done" || raw.status === "error" ? raw.status : "done";
  const startedAt = typeof raw.startedAt === "number" ? raw.startedAt : Date.now();
  const endedAt = typeof raw.endedAt === "number" ? raw.endedAt : null;
  const payload =
    raw.payload && typeof raw.payload === "object"
      ? (raw.payload as Record<string, unknown>)
      : undefined;
  return {
    id: raw.id,
    tool: raw.tool,
    reason: typeof raw.reason === "string" ? raw.reason : "",
    status,
    startedAt,
    endedAt,
    payload,
  };
}

export interface ListConversationsParams {
  q?: string;
  pinned?: boolean;
  /** False leaves every `preview` null, which spares the server a query. */
  previews?: boolean;
  limit?: number;
  offset?: number;
}

/** The list reads that start at the end of this task, by side and URL. */
const nextReads = new Map<string, Promise<ConversationSummary[] | null>>();

/**
 * List the user's chats on the side picked in the header. Calls of one task
 * for the same list share one request. A call never joins a request that was
 * already sent: that one can miss a write the caller waits for.
 *
 * Args:
 *   params: The search, filter and page.
 *   signal: Aborts the read; a read with a signal is never shared.
 *
 * Returns:
 *   The rows, or null on any failure.
 */
export async function listConversations(
  params?: ListConversationsParams,
  signal?: AbortSignal,
): Promise<ConversationSummary[] | null> {
  const q = new URLSearchParams();
  if (params?.q) q.set("q", params.q);
  if (params?.pinned !== undefined) q.set("pinned", String(params.pinned));
  if (params?.previews === false) q.set("previews", "false");
  if (params?.limit) q.set("limit", String(params.limit));
  if (params?.offset) q.set("offset", String(params.offset));
  const qs = q.toString();
  const path = `/agent/conversations${qs ? `?${qs}` : ""}`;
  // A linked Mac lists the side picked in the header.
  const source: ApiSource = webPicked() ? "hosted" : "local";
  const url = source === "hosted" ? apiUrl(path, "hosted") : `${apiBase()}${path}`;
  const engine = source === "local" && isLocalMode();
  if (engine) followEngineChats();
  const readRows = async () => {
    const rows = await readSummaries(url, source, signal);
    return engine && rows ? withEngineChats(rows, params) : rows;
  };
  if (signal) return readRows();
  const key = `${source} ${url}`;
  let read = nextReads.get(key);
  if (!read) {
    read = Promise.resolve().then(() => {
      nextReads.delete(key);
      return readRows();
    });
    nextReads.set(key, read);
  }
  return read;
}

/** Add this computer's engine chats to the rows of the server. */
async function withEngineChats(
  rows: ConversationSummary[],
  params?: ListConversationsParams,
): Promise<ConversationSummary[]> {
  const found = params?.q ? await searchEngineChats(params.q) : null;
  const chats = knownEngineChats().filter((chat) => !deletedChats.has(chat.id));
  if (chats.length === 0) return rows;
  if (!params?.q && params?.pinned === undefined && !params?.offset) linkEngineChats(rows);
  void copyReadMarks(rows);
  // A later page only gets the new state of its own rows: the first page has the other chats.
  const ids = new Set(rows.map((row) => row.id));
  const listed = params?.offset ? chats.filter((chat) => ids.has(chat.id)) : chats;
  return mergeEngineChats(rows, listed, { pinned: params?.pinned, found });
}

/**
 * Read one conversation list from `url`, keyed for `source`.
 *
 * Args:
 *   url: The full list URL.
 *   source: Where the list comes from; hosted rows get hosted keys.
 *   signal: Aborts the read.
 *
 * Returns:
 *   The rows, or null on any failure.
 */
async function readSummaries(
  url: string,
  source: ApiSource,
  signal?: AbortSignal,
): Promise<ConversationSummary[] | null> {
  try {
    const res = await fetchWithAuthRetry(url, { method: "GET", signal });
    if (!res.ok) return null;
    const rows = (await res.json()) as RawSummary[];
    // A read from before a delete can answer after it.
    return rows.map((row) => toSummary(row, source)).filter((row) => !deletedChats.has(row.id));
  } catch {
    return null;
  }
}

/** Whether `conversationId` is a hosted key: a chat on the linked web account. */
export function isHostedConversation(conversationId: string): boolean {
  return parseSourceKey(conversationId).source === "hosted";
}

/** The URL of one conversation route, on the source its key names. */
function conversationUrl(conversationId: string, suffix = ""): string {
  const { source, id } = parseSourceKey(conversationId);
  const path = `/agent/conversations/${encodeURIComponent(id)}${suffix}`;
  return source === "hosted" ? apiUrl(path, "hosted") : `${apiBase()}${path}`;
}

export async function getConversation(
  conversationId: string,
  signal?: AbortSignal,
): Promise<ConversationDetail | null> {
  return (await loadConversation(conversationId, signal)).detail;
}

/**
 * Load one conversation. `missing` is true only when the server answers 404,
 * so a server error or no network does not count as a deleted chat.
 * `onAnswer` runs when the answer starts; a long chat then still needs time to arrive.
 */
export async function loadConversation(
  conversationId: string,
  signal?: AbortSignal,
  onAnswer?: () => void,
): Promise<{ detail: ConversationDetail | null; missing: boolean }> {
  const { source, id } = parseSourceKey(conversationId);
  // An unlinked Mac would send a web id to the local backend.
  if (source === "hosted" && !hostedRunsAvailable()) return { detail: null, missing: false };
  const path = `/agent/conversations/${encodeURIComponent(id)}`;
  const mark = paneTabsLoadMark(conversationId);
  try {
    const res = await fetchWithAuthRetry(
      source === "hosted" ? apiUrl(path, "hosted") : `${apiBase()}${path}`,
      { method: "GET", signal },
    );
    onAnswer?.();
    const engine = source === "local" && isLocalMode() && isKnownEngineChat(id);
    // The engine can have a chat that the server has no row for yet.
    if (!res.ok && !(engine && res.status === 404)) return { detail: null, missing: res.status === 404 };
    const raw = res.ok ? ((await res.json()) as RawDetail) : null;
    if (raw) {
      // The pane restores its tabs from this load, so a chat switch reads the history once (SKY-1150).
      notePaneTabs(conversationId, (raw as { pane_tabs?: unknown }).pane_tabs, mark);
      noteGuestChat(conversationId, raw.owned);
    }
    if (engine) return { detail: await engineDetail(id, raw), missing: false };
    if (!raw) return { detail: null, missing: true };
    return {
      detail: {
        ...toSummary(raw, source),
        messages: readMessages(raw, source),
        keyPick: raw.own_key_model ?? null,
      },
      missing: false,
    };
  } catch (error) {
    return { detail: null, missing: error instanceof EngineError && error.code === "not_found" };
  }
}

/** Read an engine chat: the messages from before the engine, then the engine's own. */
async function engineDetail(id: string, raw: RawDetail | null): Promise<ConversationDetail> {
  const old = raw?.messages ?? [];
  const [snapshot, media, resumed] = await Promise.all([
    readEngineChat(id),
    engineMedia(id),
    old.length ? engineChatResumed(id) : null,
  ]);
  const rows: RawMessage[] = engineRows(snapshot, media);
  if (resumed === false) {
    const lost = { level: "warning", kind: "session_lost", message: msg("local_engine.chat.session_lost") };
    rows.unshift({
      role: "assistant",
      content: "",
      notices: [lost],
      created_at: snapshot.messages[0]?.createdAt ?? snapshot.chat.createdAt,
    });
  }
  if (raw) noteTools(id, raw.tool_names ?? []);
  noteRunningTurn(id, snapshot.activeTurnId);
  return {
    ...engineSummary(snapshot.chat, raw && toSummary(raw)),
    messages: toMessages([...old, ...rows]),
    keyPick: null,
    goal: snapshot.goal,
  };
}

/** The user messages of an engine chat that the server saved before the engine had the chat. */
async function oldUserTurns(id: string): Promise<number> {
  const res = await fetchWithAuthRetry(conversationUrl(id), { method: "GET" });
  if (res.status === 404) return 0;
  if (!res.ok) throw new Error(String(res.status));
  return ((await res.json()) as RawDetail).messages.filter((row) => row.role === "user").length;
}

export interface ConversationPatch {
  title?: string;
  pinned?: boolean;
  /** A workspace binds the chat to it; null clears the binding. */
  workspace?: ChatWorkspace | null;
  /** The chat's environment; null goes back to the default one. */
  environment_id?: string | null;
  /** Replaces the repositories that the user added to the chat's own one. */
  extra_repositories?: RawExtraRepository[];
  /** The chat pane's tabs (SKY-1150). */
  pane_tabs?: unknown;
}

export async function patchConversation(
  conversationId: string,
  patch: ConversationPatch,
): Promise<ConversationSummary | null> {
  if (isHostedConversation(conversationId) && !hostedRunsAvailable()) return null;
  if (!isKnownEngineChat(conversationId)) return patchRow(conversationId, patch);
  const { title, pinned } = patch;
  let chat = knownEngineChat(conversationId);
  const own = title !== undefined || pinned !== undefined;
  try {
    // The engine holds the title and the pin. The server's row follows it, as well as it can.
    if (own)
      chat = await patchEngineChat(conversationId, {
        ...(title === undefined ? {} : { title }),
        ...(pinned === undefined ? {} : { pinned }),
      });
  } catch {
    return null;
  }
  const row = await patchRow(conversationId, patch);
  if (!chat || (!own && !row)) return row;
  return engineSummary(chat, row);
}

/** Change the server's own row of a chat. */
async function patchRow(
  conversationId: string,
  patch: ConversationPatch,
): Promise<ConversationSummary | null> {
  try {
    const res = await fetchWithAuthRetry(conversationUrl(conversationId), {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(
        patch.workspace === undefined ? patch : { ...patch, workspace: rawWorkspace(patch.workspace) },
      ),
    });
    if (!res.ok) return null;
    const raw = (await res.json()) as RawSummary;
    return toSummary(raw, parseSourceKey(conversationId).source);
  } catch {
    return null;
  }
}

/**
 * Save a chat's pane tabs (SKY-1150). The save is best effort: a failure keeps the tabs on screen.
 *
 * Args:
 *   conversationId: The chat's source key.
 *   paneTabs: The tabs in their saved shape.
 *
 * Returns:
 *   True when the server saved them.
 */
export async function savePaneTabs(conversationId: string, paneTabs: unknown): Promise<boolean> {
  // A return to the chat before the server answers restores these tabs, not an older copy.
  const settle = beginPaneTabsSave(conversationId, paneTabs);
  const saved = (await patchConversation(conversationId, { pane_tabs: paneTabs })) !== null;
  settle(saved);
  return saved;
}

/**
 * Save a read or unread mark of an engine chat in the engine. Null when it is not the engine's
 * to save: another chat, or an engine that is off.
 */
async function markInEngine(conversationId: string, unread: boolean): Promise<boolean | null> {
  if (!isKnownEngineChat(conversationId)) return null;
  try {
    await setEngineChatUnread(conversationId, unread);
    return true;
  } catch (error) {
    return error instanceof EngineError && error.code === "disconnected" ? null : false;
  }
}

/** Tell the server the user read a chat now, so every tab and device clears its unread mark. */
export async function markConversationSeen(conversationId: string): Promise<boolean> {
  if (!pairedMay("PATCH /agent/conversations/{id}")) return false;
  if (isHostedConversation(conversationId) && !hostedRunsAvailable()) return false;
  const at = new Date().toISOString();
  const inEngine = await markInEngine(conversationId, false);
  if (inEngine !== null) return inEngine;
  try {
    const res = await fetchWithAuthRetry(conversationUrl(conversationId, "/seen"), { method: "POST" });
    if (res.ok && isKnownEngineChat(conversationId)) holdEngineChatMark(conversationId, false, at);
    return res.ok;
  } catch {
    return false;
  }
}

/** Clear the read mark, so the chat shows unread on every tab and device. */
export async function markConversationUnseen(conversationId: string): Promise<boolean> {
  if (!pairedMay("PATCH /agent/conversations/{id}")) return false;
  if (isHostedConversation(conversationId) && !hostedRunsAvailable()) return false;
  const at = new Date().toISOString();
  const inEngine = await markInEngine(conversationId, true);
  if (inEngine !== null) return inEngine;
  try {
    const res = await fetchWithAuthRetry(conversationUrl(conversationId, "/seen"), {
      method: "DELETE",
    });
    if (res.ok && isKnownEngineChat(conversationId)) holdEngineChatMark(conversationId, true, at);
    return res.ok;
  } catch {
    return false;
  }
}

const deletedChats = new Set<string>();
const deletingChats = new Set<string>();
const deletingListeners = new Set<() => void>();

/** Mark that the server deletes the chat now, or that its answer came. */
function setDeleting(conversationId: string, on: boolean): void {
  if (on) deletingChats.add(conversationId);
  else deletingChats.delete(conversationId);
  for (const listener of deletingListeners) listener();
}

/** Run `listener` when a delete starts or gets its answer. Returns its unsubscribe. */
export function onChatDeleting(listener: () => void): () => void {
  deletingListeners.add(listener);
  return () => deletingListeners.delete(listener);
}

/** Whether a delete of the chat waits for the server's answer. */
export function isChatDeleting(conversationId: string): boolean {
  return deletingChats.has(conversationId);
}

/** Whether the server told this window that the chat is deleted. */
export function isChatDeleted(conversationId: string): boolean {
  return deletedChats.has(conversationId);
}

export async function deleteConversation(conversationId: string): Promise<boolean> {
  if (isHostedConversation(conversationId) && !hostedRunsAvailable()) return false;
  setDeleting(conversationId, true);
  try {
    const engine = isKnownEngineChat(conversationId);
    if (engine) await deleteEngineChat(conversationId);
    const res = await fetchWithAuthRetry(conversationUrl(conversationId), { method: "DELETE" });
    // The server can have no row for an engine chat.
    const gone = res.ok || (engine && res.status === 404);
    if (gone) {
      deletedChats.add(conversationId);
      endComputerChat(conversationId);
      void computerBridge()?.chatDeleted?.(conversationId).catch(() => {});
      closePopOut(conversationId);
      forgetChatDraft(conversationId);
    }
    return gone;
  } catch {
    return false;
  } finally {
    setDeleting(conversationId, false);
  }
}

/** Keeps the whole chat in a fork. */
export const EVERY_USER_TURN = Number.MAX_SAFE_INTEGER;

/**
 * Save a new conversation with copies of the turns before one user turn.
 *
 * Args:
 *   conversationId: The source conversation key.
 *   userTurns: How many user turns, from the start, the fork keeps.
 *   askPlace: Asks where the fork of a local engine chat works; null cancels the fork.
 *
 * Returns:
 *   The new conversation, keyed on the source's side; null on any failure; undefined when the user cancels.
 */
export async function forkConversation(
  conversationId: string,
  userTurns: number,
  askPlace?: (conversationId: string) => Promise<EngineForkInput["workspace"] | null>,
): Promise<ConversationSummary | null | undefined> {
  if (isHostedConversation(conversationId) && !hostedRunsAvailable()) return null;
  if (!isKnownEngineChat(conversationId)) return forkRow(conversationId, userTurns);
  try {
    const old = await oldUserTurns(conversationId);
    // The engine does not have these messages, so the fork is an old chat too.
    if (old > 0 && userTurns <= old) return await forkRow(conversationId, userTurns);
    let afterTurnId: string | undefined;
    if (userTurns !== EVERY_USER_TURN) {
      const turn = turnAfter(await readEngineChat(conversationId), userTurns - old);
      if (!turn) return null;
      afterTurnId = turn;
    }
    const workspace = await askPlace?.(conversationId);
    if (workspace === null) return undefined;
    // The server's fork copies the messages from before the engine; the engine's fork gets the same id.
    const copy = old > 0 ? await forkRow(conversationId, old) : null;
    if (old > 0 && !copy) return null;
    const newChatId = copy?.id ?? crypto.randomUUID();
    try {
      const chat = await forkEngineChat<ChatSummary>({
        chatId: conversationId,
        newChatId,
        ...(afterTurnId ? { afterTurnId } : {}),
        ...(workspace ? { workspace } : {}),
      });
      noteEngineChat(chat);
      return engineSummary(chat, copy);
    } catch {
      if (copy) await fetchWithAuthRetry(conversationUrl(copy.id), { method: "DELETE" });
      return null;
    }
  } catch {
    return null;
  }
}

/** As `forkConversation`, for the messages that the server holds. */
async function forkRow(
  conversationId: string,
  userTurns: number,
): Promise<ConversationSummary | null> {
  try {
    const res = await fetchWithAuthRetry(conversationUrl(conversationId, "/fork"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_turns: userTurns }),
    });
    if (!res.ok) return null;
    const raw = (await res.json()) as RawSummary;
    return toSummary(raw, parseSourceKey(conversationId).source);
  } catch {
    return null;
  }
}

/**
 * Archive a chat, or take it out of the archive. The chat keeps its messages and files.
 *
 * Args:
 *   conversationId: The source conversation key.
 *   archived: True to archive, false to take it back.
 *
 * Returns:
 *   The chat's new archive time (null when it is not archived), or undefined on any failure.
 */
export async function setConversationArchived(
  conversationId: string,
  archived: boolean,
): Promise<string | null | undefined> {
  if (isHostedConversation(conversationId) && !hostedRunsAvailable()) return undefined;
  if (isKnownEngineChat(conversationId)) {
    try {
      const chat = await patchEngineChat(conversationId, { archived });
      if (archived) closePopOut(conversationId);
      // The engine holds the archive; the server's row follows it, as well as it can.
      await fetchWithAuthRetry(conversationUrl(conversationId, "/archive"), {
        method: archived ? "PUT" : "DELETE",
      }).catch(() => null);
      return engineSummary(chat).archivedAt;
    } catch {
      return undefined;
    }
  }
  try {
    const res = await fetchWithAuthRetry(conversationUrl(conversationId, "/archive"), {
      method: archived ? "PUT" : "DELETE",
    });
    if (!res.ok) return undefined;
    return ((await res.json()) as { archived_at: string | null }).archived_at;
  } catch {
    return undefined;
  }
}

/**
 * Whether a chat is in the archive. A message after the archive time brings the chat back.
 */
export function isArchivedChat(
  chat: Pick<ConversationSummary, "archivedAt" | "updatedAt">,
): boolean {
  if (!chat.archivedAt) return false;
  return new Date(chat.archivedAt).getTime() >= new Date(chat.updatedAt).getTime();
}

/**
 * Write a chat's title again from its latest messages.
 *
 * Returns:
 *   The new title that the server saved, or null on any failure.
 */
export async function regenerateConversationTitle(conversationId: string): Promise<string | null> {
  if (isHostedConversation(conversationId) && !hostedRunsAvailable()) return null;
  try {
    if (isKnownEngineChat(conversationId)) {
      const title = await regenerateEngineTitle(conversationId);
      // The engine holds the title; the server's row follows it, as well as it can.
      await patchRow(conversationId, { title });
      return title;
    }
    const res = await fetchWithAuthRetry(conversationUrl(conversationId, "/title"), {
      method: "POST",
    });
    if (!res.ok) return null;
    return ((await res.json()) as { title: string }).title;
  } catch {
    return null;
  }
}

const REWIND_ERRORS = [
  "agent.rewind.running",
  "agent.rewind.unsupported",
  "agent.rewind.files_unavailable",
  "agent.rewind.files_failed",
  "agent.rewind.failed",
] as const;

/** Why a rewind did not happen; each one is also the key of its text. */
export type RewindError = (typeof REWIND_ERRORS)[number];

async function rewindError(res: Response): Promise<RewindError> {
  const body = (await res.json().catch(() => null)) as { code?: unknown } | null;
  return REWIND_ERRORS.find((code) => code === body?.code) ?? "agent.rewind.failed";
}

/**
 * Ask what a rewind to before a user message can take back.
 *
 * Args:
 *   conversationId: The conversation key.
 *   userTurns: How many user turns, from the start, the rewind keeps.
 *
 * Returns:
 *   Whether the chat's CLI can roll back, and whether it has files to restore; or the error. A chat
 *   of the local engine also gives its plan, with the files that change.
 */
export async function previewRewind(
  conversationId: string,
  userTurns: number,
): Promise<{ conversation: boolean; files: boolean; plan?: RewindPlan } | { error: RewindError }> {
  if (isHostedConversation(conversationId) && !hostedRunsAvailable())
    return { error: "agent.rewind.failed" };
  try {
    if (isKnownEngineChat(conversationId)) {
      const keep = userTurns - (await oldUserTurns(conversationId));
      // The CLI of today cannot forget what an older session of it did.
      if (keep < 0) return { error: "agent.rewind.unsupported" };
      const plan = await planRewind(await readEngineChat(conversationId), keep);
      if (typeof plan === "string") return { error: `agent.rewind.${plan}` };
      return { conversation: true, files: plan.fingerprint !== null, plan };
    }
    const res = await fetchWithAuthRetry(
      conversationUrl(conversationId, `/rewind?user_turns=${userTurns}`),
      { method: "GET" },
    );
    if (!res.ok) return { error: await rewindError(res) };
    const raw = (await res.json()) as { conversation?: unknown; files?: unknown };
    return { conversation: raw.conversation === true, files: raw.files === true };
  } catch {
    return { error: "agent.rewind.failed" };
  }
}

/**
 * Remove a user message and all after it from a conversation.
 *
 * Args:
 *   conversationId: The conversation key.
 *   userTurns: How many user turns, from the start, the conversation keeps.
 *   restoreFiles: Also take back the CLI's edits to files since that message.
 *   plan: The plan of a local engine chat that the user confirmed.
 *
 * Returns:
 *   Null when the turns are gone, or the error when nothing changed. "look_again" also changed nothing:
 *   the files are not as in the plan. "files_left" took the turns back, but not all files.
 */
export async function rewindConversation(
  conversationId: string,
  userTurns: number,
  restoreFiles: boolean,
  plan?: RewindPlan,
): Promise<RewindError | "look_again" | "files_left" | null> {
  if (isHostedConversation(conversationId) && !hostedRunsAvailable()) return "agent.rewind.failed";
  if (plan) {
    const outcome = await runRewind(conversationId, plan, restoreFiles);
    if (outcome === "done") return null;
    if (outcome === "files_failed") return "files_left";
    return outcome === "look_again" ? outcome : `agent.rewind.${outcome}`;
  }
  try {
    const res = await fetchWithAuthRetry(conversationUrl(conversationId, "/rewind"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_turns: userTurns, restore_files: restoreFiles }),
    });
    return res.ok ? null : await rewindError(res);
  } catch {
    return "agent.rewind.failed";
  }
}

/** A chat that another user shared by link or invite, read-only for the reader. */
export interface SharedChat {
  role: "viewer" | "editor" | "owner";
  owner: string;
  conversation: ConversationDetail;
}

/**
 * Load the chat a share link opens.
 *
 * Returns:
 *   The shared chat, or null when the link is wrong, revoked or not open to the caller.
 */
export async function getSharedChat(token: string): Promise<SharedChat | null> {
  try {
    const res = await fetchWithAuthRetry(`${apiBase()}/agent/share/${encodeURIComponent(token)}`, {
      method: "GET",
    });
    if (!res.ok) return null;
    const raw = (await res.json()) as {
      role: SharedChat["role"];
      owner: string;
      conversation: RawDetail;
    };
    return {
      role: raw.role,
      owner: raw.owner,
      conversation: {
        ...toSummary(raw.conversation),
        messages: hideKickoffs(readMessages(raw.conversation)),
        keyPick: null,
      },
    };
  } catch {
    return null;
  }
}

/**
 * Copy a shared chat into the caller's own chats.
 *
 * Returns:
 *   The new chat, or null on any failure.
 */
export async function forkSharedChat(token: string): Promise<ConversationSummary | null> {
  try {
    const res = await fetchWithAuthRetry(
      `${apiBase()}/agent/share/${encodeURIComponent(token)}/fork`,
      {
        method: "POST",
      },
    );
    if (!res.ok) return null;
    return toSummary((await res.json()) as RawSummary);
  } catch {
    return null;
  }
}

/** A chat that another user shared with the caller by invite. */
export interface SharedChatItem {
  token: string;
  conversationId: string;
  title: string;
  owner: string;
  role: "viewer" | "editor";
  updatedAt: string;
}

/**
 * List the chats that other users shared with the caller, newest first.
 *
 * Returns:
 *   The shared chats, or an empty list on any failure.
 */
export async function listSharedChats(): Promise<SharedChatItem[]> {
  try {
    const res = await fetchWithAuthRetry(`${apiBase()}/agent/shared-with-me`, { method: "GET" });
    if (!res.ok) return [];
    const raw = (await res.json()) as Array<{
      token: string;
      conversation_id: string;
      title: string;
      owner: string;
      role: SharedChatItem["role"];
      updated_at: string;
    }>;
    return raw.map((r) => ({
      token: r.token,
      conversationId: r.conversation_id,
      title: r.title,
      owner: r.owner,
      role: r.role,
      updatedAt: r.updated_at,
    }));
  } catch {
    return [];
  }
}
