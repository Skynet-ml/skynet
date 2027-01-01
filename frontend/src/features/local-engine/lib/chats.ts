/** The engine's chats in Skynet's own chat list: one row for each chat, in one order. */
import type { ConversationSummary } from "@/features/agent-panel";
import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";
import { pairedMay } from "@/shared/lib/paired-may";
import type { ChatSnapshot, ChatSummary } from "../types";
import { isEngineChat, watchEngineChats } from "./active";
import { engineCall, forkEngineChat } from "./client";

/** Every list in the window reads again on it; `use-conversation-store.ts` listens. */
const CHATS_CHANGED = "skynet:conversations-changed";
const SAVED_KEY = "skynet.engine.chats";
/** The read and unread marks that the engine did not get, because it did not answer. */
const MARKS_KEY = "skynet.engine.read_marks";

interface ReadMark {
  unread: boolean;
  at: string;
}

let live: readonly ChatSummary[] | null = null;
let saved: readonly ChatSummary[] | null = null;
let listening = false;
/** The engine is off or failed, so the last state of a chat is not its state now. */
let engineEnded = false;
const linked = new Set<string>();
/** The chats whose old read mark went to the engine, or is on its way. */
const copiedMarks = new Set<string>();
/** The chats that the user marked here: an old mark must not go over that. */
const ownMarks = new Set<string>();
/** The old marks on their way. */
const copying = new Map<string, Promise<unknown>>();

function savedChats(): readonly ChatSummary[] {
  if (saved) return saved;
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(SAVED_KEY) ?? "[]");
    saved = Array.isArray(value) ? (value as ChatSummary[]) : [];
  } catch {
    saved = [];
  }
  return saved;
}

function keep(chats: readonly ChatSummary[]): void {
  const before = live && !engineEnded && JSON.stringify(live);
  engineEnded = false;
  const now = JSON.stringify(chats);
  live = chats;
  // A new list costs a read of the server's list, so only a real change asks for one.
  if (before === now) return;
  try {
    window.localStorage.setItem(SAVED_KEY, now);
  } catch {
    // Without the copy, the next start of the app shows these chats a moment later.
  }
  window.dispatchEvent(new Event(CHATS_CHANGED));
}

/** The engine's chats. Until its first list arrives, the list from the last time, so no row jumps in later. */
export function knownEngineChats(): readonly ChatSummary[] {
  return live ?? savedChats();
}

/** Whether the engine gives chats now, or gave them the last time and is not off now. */
export function engineHasChats(): boolean {
  if (live !== null) return true;
  if (engineEnded) return false;
  try {
    return window.localStorage.getItem(SAVED_KEY) !== null;
  } catch {
    return false;
  }
}

/** Calls back after each change of the known chats. Call the result to stop. */
export function onEngineChats(cb: () => void): () => void {
  window.addEventListener(CHATS_CHANGED, cb);
  return () => window.removeEventListener(CHATS_CHANGED, cb);
}

export function knownEngineChat(id: string): ChatSummary | undefined {
  return knownEngineChats().find((chat) => chat.id === id);
}

/** As `isEngineChat`, but it also knows the chats of the last time before the first list arrives. */
export function isKnownEngineChat(id: string | null | undefined): boolean {
  return !!id && (isEngineChat(id) || knownEngineChat(id) !== undefined);
}

/** Holds a changed or new chat until the engine's next list. */
export function noteEngineChat(chat: ChatSummary): void {
  const others = knownEngineChats().filter((each) => each.id !== chat.id);
  keep([...others, chat]);
}

function forgetEngineChat(id: string): void {
  keep(knownEngineChats().filter((chat) => chat.id !== id));
}

/** Each list read asks the engine again, so only the first end asks for a read. */
function noteEnd(): void {
  if (engineEnded) return;
  engineEnded = true;
  window.dispatchEvent(new Event(CHATS_CHANGED));
}

/** Follows the engine's list for as long as the window lives. Call it at each list read. */
export function followEngineChats(): void {
  if (!listening) {
    listening = true;
    watchEngineChats(keep, noteEnd);
    return;
  }
  // A watch that ended for good starts again only when somebody new listens.
  watchEngineChats(() => {})();
}

function activityOf(chat: ChatSummary): ConversationSummary["activity"] {
  if (engineEnded) return "idle";
  if (chat.needsAnswer || chat.status === "waiting") return "waiting";
  return chat.status === "starting" || chat.status === "running" || chat.status === "queued" ? "working" : "idle";
}

function waitingMarks(): Record<string, ReadMark> {
  try {
    return JSON.parse(window.localStorage.getItem(MARKS_KEY) ?? "{}") as Record<string, ReadMark>;
  } catch {
    return {};
  }
}

function putWaitingMark(chatId: string, mark: ReadMark | undefined): void {
  const { [chatId]: _old, ...others } = waitingMarks();
  try {
    window.localStorage.setItem(MARKS_KEY, JSON.stringify(mark ? { ...others, [chatId]: mark } : others));
  } catch {
    // Without the copy, the engine keeps its own mark.
  }
}

/**
 * The engine holds the read mark, but a mark that it did not get yet is newer. A chat without one
 * there, and an engine that is off, use the mark of Skynet's row.
 */
function lastSeenOf(chat: ChatSummary, row?: ConversationSummary | null): string | null {
  const waiting = waitingMarks()[chat.id];
  // Skynet's server has each waiting mark too, and with the engine off also the marks after it.
  if (waiting && engineEnded && row?.lastSeenAt !== undefined) return row.lastSeenAt;
  if (waiting?.unread) return null;
  if (chat.unread === false) return chat.updatedAt;
  if (waiting) return waiting.at;
  if (chat.unread === true && !engineEnded) return null;
  return row?.lastSeenAt === undefined ? chat.updatedAt : row.lastSeenAt;
}

/** One list row. The engine gives the state of the chat; Skynet's row gives what only Skynet knows. */
export function engineSummary(chat: ChatSummary, row?: ConversationSummary | null): ConversationSummary {
  return {
    preview: null,
    ...row,
    lastSeenAt: lastSeenOf(chat, row),
    id: chat.id,
    title: chat.title,
    pinned: chat.pinned,
    archivedAt: chat.archived ? chat.updatedAt : null,
    createdAt: row?.createdAt ?? chat.createdAt,
    updatedAt: chat.updatedAt,
    activity: activityOf(chat),
    pull: chat.pull ?? null,
    branchPull: chat.branchPull,
    issues: chat.issues,
    // The saved list is from an earlier time, when other programs and subagents ran.
    runningTerminals: live && !engineEnded ? chat.runningTerminals : undefined,
    runningSubagents: live && !engineEnded ? chat.runningSubagents : undefined,
    // The saved list can be from an older app.
    account: chat.model?.account,
    earlierAccounts: chat.earlierAccounts,
    // The server's row can still name the project that the chat left.
    workspace: chat.noProject
      ? null
      : {
          provider: "local",
          repository: null,
          path: row?.workspace?.path ?? chat.folder,
          envMode: chat.worktreePath ? "worktree" : "local",
          ...(chat.worktreePath ? { worktreePath: chat.worktreePath } : {}),
          ...(chat.worktreePath && chat.branch ? { worktreeBranch: chat.branch } : {}),
        },
  };
}

function byOrder(a: ConversationSummary, b: ConversationSummary): number {
  return (
    Number(b.pinned) - Number(a.pinned) ||
    new Date(b.updatedAt).getTime() - new Date(a.updatedAt).getTime() ||
    a.id.localeCompare(b.id)
  );
}

/**
 * Puts the engine's chats into a list that Skynet's server gave.
 *
 * `found` holds the chats that match a search, with the text around the match; null without a search.
 */
export function mergeEngineChats(
  rows: readonly ConversationSummary[],
  chats: readonly ChatSummary[],
  { pinned, found = null }: { pinned?: boolean; found?: ReadonlyMap<string, string | null> | null } = {},
): ConversationSummary[] {
  const byId = new Map(rows.map((row) => [row.id, row]));
  const merged = new Map(byId);
  for (const chat of chats) {
    // A side chat shows only in its chat's side pane.
    if (chat.sideChat) {
      merged.delete(chat.id);
      continue;
    }
    const row = byId.get(chat.id);
    if (!row && found && !found.has(chat.id)) continue;
    const summary = engineSummary(chat, row);
    merged.set(chat.id, { ...summary, preview: summary.preview ?? found?.get(chat.id) ?? null });
  }
  return [...merged.values()].filter((row) => pinned === undefined || row.pinned === pinned).sort(byOrder);
}

/** The chats whose title or text has `query`. A failed text search leaves the title matches. */
export async function searchEngineChats(query: string): Promise<Map<string, string | null>> {
  const wanted = query.trim().toLowerCase();
  const found = new Map<string, string | null>();
  for (const chat of knownEngineChats())
    if (!chat.sideChat && chat.title.toLowerCase().includes(wanted)) found.set(chat.id, null);
  try {
    const hits = await engineCall<ReadonlyArray<{ chatId: string; snippet: string }>>("threads", "search", query);
    for (const { chatId, snippet } of hits) {
      if (knownEngineChat(chatId)?.sideChat) continue;
      if (!found.get(chatId)) found.set(chatId, snippet || null);
    }
  } catch {
    // The title matches stay.
  }
  return found;
}

/** Asks the server to make its row for each chat that has none, once per chat: the workspace and the first read mark need the row. */
export function linkEngineChats(rows: readonly ConversationSummary[]): void {
  const known = new Set(rows.map((row) => row.id));
  const missing = (live ?? [])
    .filter((chat) => !chat.sideChat && !known.has(chat.id) && !linked.has(chat.id))
    .map((chat) => chat.id);
  if (missing.length === 0) return;
  for (const id of missing) linked.add(id);
  void fetchWithAuthRetry(apiUrl("/local/cli-sessions/links", "local"), { method: "POST" })
    .then((response) => {
      if (!response.ok) throw new Error();
    })
    .catch(() => {
      for (const id of missing) linked.delete(id);
    });
}

/** Saves in the engine whether the user read a chat. */
export async function setEngineChatUnread(chatId: string, unread: boolean): Promise<void> {
  ownMarks.add(chatId);
  // An older mark on its way must not land after this one. The engine marks a chat unread in two steps.
  await sending;
  await copying.get(chatId)?.catch(() => {});
  const waiting = waitingMarks()[chatId];
  if (waiting) putWaitingMark(chatId, undefined);
  try {
    await sendMark(chatId, unread);
  } catch (error) {
    ownMarks.delete(chatId);
    if (waiting) putWaitingMark(chatId, waiting);
    throw error;
  }
}

/** Holds a mark that the engine did not get, until it answers again. */
export function holdEngineChatMark(chatId: string, unread: boolean, at: string): void {
  ownMarks.add(chatId);
  putWaitingMark(chatId, { unread, at });
}

let sending: Promise<void> | null = null;

/** Gives the engine the marks that it did not get. */
function sendWaitingMarks(): Promise<void> {
  sending ??= (async () => {
    for (const [chatId, mark] of Object.entries(waitingMarks())) {
      try {
        await sendMark(chatId, mark.unread, mark.at);
      } catch (error) {
        if ((error as { code?: string }).code === "disconnected") return;
        // The engine refuses the mark, for example because the chat is gone.
      }
      // The user can mark the chat again during the call.
      if (waitingMarks()[chatId]?.at === mark.at) putWaitingMark(chatId, undefined);
    }
  })().finally(() => {
    sending = null;
  });
  return sending;
}

/** `at` is the time of an older mark. A chat that changed after it can still be unread. */
async function sendMark(chatId: string, unread: boolean, at?: string): Promise<void> {
  // A link that only reads leaves the marks of the owner.
  if (!pairedMay("POST /local/engine/v1/threads/markRead")) return;
  const before = knownEngineChat(chatId);
  await (at && !unread
    ? engineCall("threads", "markRead", chatId, at)
    : engineCall("threads", unread ? "markUnread" : "markRead", chatId));
  // A list that came during the call is newer than this answer.
  if (!before || knownEngineChat(chatId) !== before || before.unread === unread) return;
  if (at && !unread && Date.parse(before.updatedAt) > Date.parse(at)) return;
  keep(knownEngineChats().map((chat) => (chat === before ? { ...chat, unread } : chat)));
}

/**
 * Gives the engine the read marks that Skynet's server holds from before the engine had its own.
 * The engine then has a mark for the chat, so each chat goes over one time. The marks that the
 * engine did not get while it was off go first.
 */
export async function copyReadMarks(rows: readonly ConversationSummary[]): Promise<void> {
  if (!live || engineEnded || !pairedMay("POST /local/engine/v1/threads/markRead")) return;
  if (Object.keys(waitingMarks()).length > 0) await sendWaitingMarks();
  if (engineEnded) return;
  const seen = new Map(rows.map((row) => [row.id, row.lastSeenAt]));
  const missing = live.filter(
    (chat) => chat.unread === null && seen.get(chat.id) !== undefined && !copiedMarks.has(chat.id) && !ownMarks.has(chat.id),
  );
  for (const { id } of missing) copiedMarks.add(id);
  for (const { id } of missing) {
    // The user can read the chat, or mark it, while the others go over.
    if (ownMarks.has(id) || knownEngineChat(id)?.unread !== null) continue;
    const at = seen.get(id);
    try {
      const copy = at ? engineCall("threads", "markRead", id, at) : engineCall("threads", "markUnread", id);
      copying.set(id, copy);
      await copy;
    } catch (error) {
      // The engine refuses "unread" for a chat without an answer: there is nothing to read.
      if ((error as { code?: string }).code !== "refused") copiedMarks.delete(id);
    } finally {
      copying.delete(id);
    }
  }
}

/** Changes the engine's own fields of a chat, and gives the changed chat. */
export async function patchEngineChat(
  chatId: string,
  patch: { title?: string; pinned?: boolean; archived?: boolean },
): Promise<ChatSummary> {
  if (patch.title !== undefined) await engineCall("threads", "rename", chatId, patch.title);
  if (patch.pinned !== undefined) await engineCall("threads", "setPinned", chatId, patch.pinned);
  if (patch.archived !== undefined) await engineCall("threads", "setArchived", chatId, patch.archived);
  const chat = { ...(knownEngineChat(chatId) ?? (await engineCall<ChatSnapshot>("threads", "get", chatId)).chat), ...patch };
  noteEngineChat(chat);
  return chat;
}

/** Lets the engine write a new title from the chat's messages. The engine has saved it when this ends. */
export async function regenerateEngineTitle(chatId: string): Promise<string> {
  const title = await engineCall<string>("threads", "regenerateTitle", chatId);
  const chat = knownEngineChat(chatId);
  if (chat) noteEngineChat({ ...chat, title });
  return title;
}

/** Deletes a chat in the engine. A chat that is gone already counts as deleted. */
export async function deleteEngineChat(chatId: string): Promise<void> {
  try {
    await engineCall("threads", "delete", chatId);
  } catch (error) {
    if ((error as { code?: string }).code !== "not_found") throw error;
  }
  forgetEngineChat(chatId);
}

/** Starts a side chat of `chatId`. It works beside its chat, also while that chat works. */
export async function startSideChat(chatId: string): Promise<ChatSummary> {
  const chat = await forkEngineChat<ChatSummary>({ chatId, newChatId: crypto.randomUUID(), sideChat: true });
  noteEngineChat(chat);
  return chat;
}

/** Deletes a side chat that got no message. One with a message stays. */
export async function dropUnusedSideChat(chatId: string): Promise<void> {
  await engineCall("threads", "dropUnused", chatId);
}

/** Reads a chat with all its earlier messages. */
export async function readEngineChat(chatId: string): Promise<ChatSnapshot> {
  let snapshot = await engineCall<ChatSnapshot>("threads", "get", chatId);
  while (snapshot.hasEarlier) {
    const { length } = snapshot.messages;
    snapshot = await engineCall<ChatSnapshot>("threads", "loadEarlier", chatId);
    if (snapshot.messages.length <= length) break;
  }
  return snapshot;
}

/** Whether the engine's chat goes on from the old CLI session; null when the chat has no such note. */
export async function engineChatResumed(chatId: string): Promise<boolean | null> {
  const path = `/local/cli-sessions/history/${encodeURIComponent(chatId)}`;
  const response = await fetchWithAuthRetry(apiUrl(path, "local"), {}).catch(() => null);
  if (!response?.ok) return null;
  return ((await response.json()) as { resumed: boolean | null }).resumed;
}
