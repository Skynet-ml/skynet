"use client";

// Conversation-store hook backing the agent panel's history drawer.
//
// Owns the *index* of conversations (summaries shown in the drawer) plus the
// currently-active conversation id. Loading the full message history is left
// to the panel: when a row is opened, the panel calls ``getConversation``
// directly and seeds its useGeneralistAgent messages from the result.
//
// Mutations (rename / pin / delete) show in the active list optimistically and
// reconcile against the server response. A failed rename, pin, unread mark or
// workspace change reverts only that edit and says so in one toast.
//
// Unread tracking: the server stores when the user last read each chat
// (``last_seen_at``), so every tab and device agrees. A row is "unread" when
// its ``updated_at`` is newer than that time (or the chat was never read).
// Caller marks a conversation seen on pick, on every conversation_meta for the
// active row, and when the shown chat's turn ends or the user leaves it
// (use-seen-on-leave). A seen mark shows at once from an in-tab map, before the
// next list read brings the server's time.

import * as React from "react";
import { toast } from "react-toastify";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";
import { useIsCurrentSide, useSourceSwap } from "@/shared/hooks/use-source-swap";
import { NO_EDITS_IN_ROWS, chatEdits } from "@/shared/lib/list-edits";
import { msg } from "@/shared/lib/messages";

import type { ChatActivityIds } from "@/shared/ui/sidebar-row-status";
import {
  deleteConversation,
  getConversation,
  listConversations,
  markConversationSeen,
  markConversationUnseen,
  patchConversation,
  regenerateConversationTitle,
  setConversationArchived,
  type ConversationSummary,
  type ListConversationsParams,
} from "../lib/conversation-api";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { rawExtras, sameWorktree, workspaceKey, type ChatWorkspace } from "../lib/chat-workspace.ts";

// The old browser-only read map; the server's ``last_seen_at`` replaces it.
const LEGACY_LAST_SEEN_KEY = "app.agent.conversations.lastSeen";

// The sidebar and the agent panel read the list again this often while the tab
// shows, so a turn on another tab or device shows its live mark within this time.
const POLL_MS = 15_000;

// The panel and the sidebar's Chats view each hold a store. A change in one
// tells the others to read the list again, so both show the same chats.
const CONVERSATIONS_CHANGED_EVENT = "skynet:conversations-changed";

const pollers = new Set<() => void>();
let pollTimer = 0;

function pollAll(): void {
  if (document.visibilityState === "hidden") return;
  for (const read of pollers) read();
}

/**
 * Call `read` on each poll tick, until the returned function runs. All stores
 * use one timer and one listener: only reads of one task share a request, and
 * a browser runs each timer and each listener on its own.
 */
function startPolling(read: () => void): () => void {
  if (pollers.size === 0) {
    pollTimer = window.setInterval(pollAll, POLL_MS);
    document.addEventListener("visibilitychange", pollAll);
  }
  pollers.add(read);
  return () => {
    pollers.delete(read);
    if (pollers.size > 0) return;
    window.clearInterval(pollTimer);
    document.removeEventListener("visibilitychange", pollAll);
  };
}

type LastSeenMap = Record<string, string>;

// The seen marks this tab made, shared by every store in the tab, until a
// list read brings the server's time.
const NO_LAST_SEEN: LastSeenMap = {};
let lastSeenSnapshot: LastSeenMap = NO_LAST_SEEN;
const lastSeenListeners = new Set<() => void>();

function subscribeLastSeen(listener: () => void): () => void {
  lastSeenListeners.add(listener);
  return () => lastSeenListeners.delete(listener);
}

function lastSeenNow(): LastSeenMap {
  return lastSeenSnapshot;
}

function serverLastSeen(): LastSeenMap {
  return NO_LAST_SEEN;
}

/** One unread mark, and whether the server saved it. */
interface UnreadMark {
  saved: boolean;
}

// The chats the user marked unread in this tab. A list read can still carry
// the old read time, so a mark keeps its chat unread until the next seen mark,
// or until a list read that started after the server saved the mark. That list
// tells whether another tab or device read the chat since, with no clock compared.
const NO_MARKED_UNREAD: ReadonlyMap<string, UnreadMark> = new Map();
let markedUnreadSnapshot: ReadonlyMap<string, UnreadMark> = NO_MARKED_UNREAD;
const NO_SAVED_MARKS: ReadonlySet<UnreadMark> = new Set();

// Each chat's last seen or unread write. The next one waits for it, so they
// reach the server in the order the user made them.
const seenWrites = new Map<string, Promise<boolean>>();

function queueSeenWrite(id: string, write: () => Promise<boolean>): Promise<boolean> {
  const queued = (seenWrites.get(id) ?? Promise.resolve(true)).then(write);
  seenWrites.set(id, queued);
  return queued;
}

function markedUnreadNow(): ReadonlyMap<string, UnreadMark> {
  return markedUnreadSnapshot;
}

function serverMarkedUnread(): ReadonlyMap<string, UnreadMark> {
  return NO_MARKED_UNREAD;
}

/** Whether the user marked this chat unread, so leaving it must not mark it seen. */
export function isMarkedUnread(id: string): boolean {
  return markedUnreadSnapshot.has(id);
}

function dropUnreadMark(id: string): void {
  if (!markedUnreadSnapshot.has(id)) return;
  const next = new Map(markedUnreadSnapshot);
  next.delete(id);
  markedUnreadSnapshot = next;
}

function markSeenShared(id: string): void {
  lastSeenSnapshot = { ...lastSeenSnapshot, [id]: new Date().toISOString() };
  dropUnreadMark(id);
  for (const listener of lastSeenListeners) listener();
  void queueSeenWrite(id, () => markConversationSeen(id));
}

function markUnreadShared(id: string): void {
  const { [id]: seenHere, ...rest } = lastSeenSnapshot;
  lastSeenSnapshot = rest;
  const mark: UnreadMark = { saved: false };
  markedUnreadSnapshot = new Map(markedUnreadSnapshot).set(id, mark);
  for (const listener of lastSeenListeners) listener();
  void saveUnreadMark(id, mark, seenHere);
}

/** Save the mark. A failed save takes it back, as every failed edit here does. */
async function saveUnreadMark(id: string, mark: UnreadMark, seenHere?: string): Promise<void> {
  mark.saved = await queueSeenWrite(id, () => markConversationUnseen(id));
  if (mark.saved || markedUnreadSnapshot.get(id) !== mark) return;
  dropUnreadMark(id);
  if (seenHere) lastSeenSnapshot = { ...lastSeenSnapshot, [id]: seenHere };
  for (const listener of lastSeenListeners) listener();
  toast.error(msg("sidebar.chats.unread_failed"));
}

function latest(a: string | null | undefined, b: string | undefined): number | null {
  const times = [a, b].filter((t): t is string => !!t).map((t) => new Date(t).getTime());
  return times.length ? Math.max(...times) : null;
}

export interface ConversationStoreState {
  conversations: ConversationSummary[];
  loading: boolean;
  /** The last read of the list failed; rows from an earlier read stay. */
  loadFailed: boolean;
  /** A Local/Web switch is in progress: the listed chats belong to the other side. */
  swapping: boolean;
  activeId: string | null;
  unreadIds: ReadonlySet<string>;
  /** Chats the server reports working or waiting, from any tab or device. */
  serverActivity: ChatActivityIds;
  setActiveId: (id: string | null) => void;
  refresh: (params?: ListConversationsParams) => Promise<void>;
  rename: (id: string, title: string) => Promise<void>;
  togglePin: (id: string, pinned: boolean) => Promise<void>;
  /** Archive a chat or take it back. Resolves false when the save fails. */
  setArchived: (id: string, archived: boolean) => Promise<boolean>;
  /** Write a chat's title again from its latest messages. */
  regenerateTitle: (id: string) => Promise<void>;
  /** Bind a chat to a repository or folder, or clear it with null. Resolves false when the save fails. */
  setWorkspace: (id: string, workspace: ChatWorkspace | null) => Promise<boolean>;
  /** Set the environment of a web chat; null for the default one. Resolves false when the save failed. */
  setEnvironment: (id: string, environmentId: string | null) => Promise<boolean>;
  /** Show a binding the server already saved (the agent's own change), with no save. */
  noteWorkspace: (id: string, workspace: ChatWorkspace | null) => void;
  remove: (id: string) => Promise<boolean>;
  upsertFromMeta: (id: string, title: string, updatedAt?: string) => void;
  /** Set a model title, only on a listed row that still shows ``cutTitle``. */
  applyTitle: (id: string, title: string, cutTitle: string) => void;
  /** Read a chat's saved title again, when its stream closed before the model title came.
   *  Resolves true when the model title is there. */
  reloadTitle: (id: string, cutTitle: string) => Promise<boolean>;
  markSeen: (id: string) => void;
  /** Show the chat unread again, here and on the server. */
  markUnread: (id: string) => void;
  /** Read the list again here and in every other store, as after a saved reply. */
  resync: () => void;
}

export interface UseConversationStoreArgs {
  enabled: boolean;
  /** Read the list again every POLL_MS while the tab shows, and when it comes back into view. */
  poll?: boolean;
}

export function useConversationStore(args: UseConversationStoreArgs): ConversationStoreState {
  const { enabled, poll = false } = args;
  const [rows, setConversations] = React.useState<ConversationSummary[]>([]);
  // The renames and pins that the rows on hand already hold.
  const [editsInRows, setEditsInRows] = React.useState(NO_EDITS_IN_ROWS);
  const edits = chatEdits.useEdits();
  const conversations = React.useMemo(
    () => chatEdits.show(rows, editsInRows, (row) => row.id),
    [rows, editsInRows, edits],
  );
  const [loading, setLoading] = React.useState(false);
  const [loadFailed, setLoadFailed] = React.useState(false);
  const [activeId, setActiveId] = React.useState<string | null>(null);
  const lastSeen = React.useSyncExternalStore(subscribeLastSeen, lastSeenNow, serverLastSeen);
  const markedUnread = React.useSyncExternalStore(
    subscribeLastSeen,
    markedUnreadNow,
    serverMarkedUnread,
  );
  // The marks the server had saved before it sent the rows on hand.
  const [marksInRows, setMarksInRows] = React.useState(NO_SAVED_MARKS);
  const { web } = useResourceMode();
  const [rowsSide, setRowsSide] = React.useState(web);
  const swapping = useSourceSwap(web) || rowsSide !== web;
  const isCurrentSide = useIsCurrentSide(web);

  // Each chat's cut title that a model title replaced. A later meta event or
  // an older list reply can still carry the cut title; neither may undo it.
  const replacedCutTitles = React.useRef(new Map<string, string>());
  const instance = React.useRef({});

  const announce = React.useCallback(() => {
    window.dispatchEvent(
      new window.CustomEvent(CONVERSATIONS_CHANGED_EVENT, { detail: instance.current }),
    );
  }, []);

  // The last list params (the search query), so a refresh that another store
  // asks for keeps the search the user typed here.
  const lastParams = React.useRef<ListConversationsParams | undefined>(undefined);
  // Only the newest list request may write the rows; an older reply can come last.
  const listSeq = React.useRef(0);

  const refresh = React.useCallback(
    async (params?: ListConversationsParams) => {
      if (!enabled) return;
      lastParams.current = params;
      const seq = ++listSeq.current;
      const savedMarks = new Set([...markedUnreadSnapshot.values()].filter((mark) => mark.saved));
      const savedEdits = chatEdits.savedNow();
      setLoading(true);
      // No row of the panel shows the preview text.
      const rows = await listConversations({ ...params, previews: false });
      if (!isCurrentSide(web) || seq !== listSeq.current) return;
      setLoading(false);
      setLoadFailed(rows === null);
      // A list that left before a model title came back still holds the cut
      // title; keep the model title on those rows.
      if (rows !== null) {
        // A row past its cut title ends the guard, so a later rename back to
        // that text (also from another tab) shows.
        for (const row of rows) {
          if (replacedCutTitles.current.get(row.id) !== row.title) replacedCutTitles.current.delete(row.id);
        }
        setMarksInRows(savedMarks);
        setEditsInRows(savedEdits);
        setConversations((prev) =>
          rows.map((row) => {
            if (replacedCutTitles.current.get(row.id) !== row.title) return row;
            const shown = prev.find((p) => p.id === row.id);
            return shown ? { ...row, title: shown.title } : row;
          }),
        );
      }
      setRowsSide(web);
    },
    [enabled, web, isCurrentSide],
  );

  React.useEffect(() => {
    if (!enabled) return;
    void refresh(lastParams.current);
  }, [enabled, refresh]);

  React.useEffect(() => {
    try {
      window.localStorage.removeItem(LEGACY_LAST_SEEN_KEY);
    } catch {
      /* storage disabled */
    }
  }, []);

  React.useEffect(() => {
    if (!enabled || !poll) return;
    return startPolling(() => void refresh(lastParams.current));
  }, [enabled, poll, refresh]);

  React.useEffect(() => {
    if (!enabled) return;
    const onChanged = (e: Event) => {
      if ((e as CustomEvent).detail !== instance.current) void refresh(lastParams.current);
    };
    window.addEventListener(CONVERSATIONS_CHANGED_EVENT, onChanged);
    return () => window.removeEventListener(CONVERSATIONS_CHANGED_EVENT, onChanged);
  }, [enabled, refresh]);

  const applyPatch = React.useCallback((updated: ConversationSummary) => {
    setConversations((prev) => prev.map((row) => (row.id === updated.id ? updated : row)));
  }, []);

  const rename = React.useCallback(
    async (id: string, title: string) => {
      const trimmed = title.trim();
      if (!trimmed) return;
      const before = rows.find((row) => row.id === id)?.title;
      try {
        await chatEdits.change([id], { title: trimmed }, async () => {
          const updated = await patchConversation(id, { title: trimmed });
          if (!updated) throw new Error("rename failed");
          replacedCutTitles.current.delete(id);
          applyPatch(updated);
        });
        announce();
      } catch {
        toast.error(msg("sidebar.rename.failed"));
        // The server may have saved a model title while the rename was in
        // flight, so the earlier title can be stale: read the saved one. A
        // title that came to the row since then is newer than this read.
        const detail = await getConversation(id);
        if (!detail?.title) return;
        const { title: saved } = detail;
        setConversations((rows) =>
          rows.map((row) => (row.id === id && row.title === before ? { ...row, title: saved } : row)),
        );
      }
    },
    [rows, applyPatch, announce],
  );

  const togglePin = React.useCallback(
    async (id: string, pinned: boolean) => {
      try {
        await chatEdits.change([id], { pinned }, async () => {
          const updated = await patchConversation(id, { pinned });
          if (!updated) throw new Error("pin failed");
          applyPatch(updated);
        });
        announce();
      } catch {
        toast.error(msg(pinned ? "sidebar.pin.failed" : "sidebar.unpin.failed"));
      }
    },
    [applyPatch, announce],
  );

  const setArchived = React.useCallback(
    async (id: string, archived: boolean) => {
      const time = archived ? new Date().toISOString() : null;
      try {
        await chatEdits.change([id], { archivedAt: time }, async () => {
          const archivedAt = await setConversationArchived(id, archived);
          if (archivedAt === undefined) throw new Error("archive failed");
          setConversations((rows) =>
            rows.map((row) => (row.id === id ? { ...row, archivedAt } : row)),
          );
          return { patch: { archivedAt } };
        });
        announce();
        return true;
      } catch {
        toast.error(msg(archived ? "sidebar.chats.archive_failed" : "sidebar.chats.unarchive_failed"));
        return false;
      }
    },
    [announce],
  );

  const regenerateTitle = React.useCallback(
    async (id: string) => {
      const title = await regenerateConversationTitle(id);
      if (!title) {
        toast.error(msg("sidebar.chats.regenerate_title_failed"));
        return;
      }
      replacedCutTitles.current.delete(id);
      setConversations((rows) => rows.map((row) => (row.id === id ? { ...row, title } : row)));
      announce();
    },
    [announce],
  );

  const setWorkspace = React.useCallback(
    async (id: string, workspace: ChatWorkspace | null) => {
      const before = conversations.find((row) => row.id === id);
      setConversations((rows) =>
        rows.map((row) => (row.id === id ? { ...row, workspace } : row)),
      );
      // Only the changed part goes to the server, so another tab's change of the other part stays.
      const own = before?.workspace;
      const sameOwn =
        own &&
        workspace &&
        workspaceKey(own) === workspaceKey(workspace) &&
        (own.branch ?? null) === (workspace.branch ?? null) &&
        sameWorktree(own, workspace);
      const updated = await patchConversation(id, {
        ...(sameOwn ? {} : { workspace }),
        ...(sameOwn || (!before && workspace?.extras)
          ? { extra_repositories: rawExtras(workspace) }
          : {}),
      });
      if (updated) {
        applyPatch(updated);
        announce();
      } else if (before) {
        setConversations((rows) =>
          rows.map((row) => (row.id === id ? { ...row, workspace: before.workspace } : row)),
        );
      }
      if (!updated) toast.error(msg("agent.workspace.save_failed"));
      return updated !== null;
    },
    [conversations, applyPatch, announce],
  );

  const setEnvironment = React.useCallback(
    async (id: string, environmentId: string | null) => {
      const before = conversations.find((row) => row.id === id);
      const show = (shown: string | null | undefined) =>
        setConversations((rows) =>
          rows.map((row) => (row.id === id ? { ...row, environmentId: shown } : row)),
        );
      show(environmentId);
      const updated = await patchConversation(id, { environment_id: environmentId });
      if (updated) {
        applyPatch(updated);
        announce();
      } else if (before) {
        show(before.environmentId);
      }
      return updated !== null;
    },
    [conversations, applyPatch, announce],
  );

  const noteWorkspace = React.useCallback((id: string, workspace: ChatWorkspace | null) => {
    setConversations((rows) => rows.map((row) => (row.id === id ? { ...row, workspace } : row)));
  }, []);

  const remove = React.useCallback(
    async (id: string) => {
      const ok = await deleteConversation(id);
      // The row stays until the server says that the chat is gone.
      if (ok) {
        setConversations((rows) => rows.filter((row) => row.id !== id));
        announce();
      }
      return ok;
    },
    [announce],
  );

  const upsertFromMeta = React.useCallback((id: string, title: string, updatedAt?: string) => {
    setConversations((prev) => {
      // Read in the updater: ``applyTitle`` writes the map in its own updater,
      // which runs only when React processes the queue.
      const stale = replacedCutTitles.current.get(id) === title;
      const existing = prev.find((row) => row.id === id);
      // The server's time when the turn names it: it is compared with other server times.
      const now = updatedAt ?? new Date().toISOString();
      // The server marks the chat read at the same time, for the user who wrote the message.
      const read = updatedAt ? { lastSeenAt: updatedAt } : {};
      if (existing) {
        // Conversation already in the index — just bump updated_at so it
        // floats to the top after the next sort.
        return prev.map((row) =>
          row.id === id ? { ...row, ...read, updatedAt: now, title: stale ? row.title : title } : row,
        );
      }
      const stub: ConversationSummary = {
        id,
        title,
        pinned: false,
        archivedAt: null,
        createdAt: now,
        updatedAt: now,
        preview: null,
        ...read,
      };
      return [stub, ...prev];
    });
    announce();
  }, [announce]);

  // The title lands seconds after the chat starts. A row the user deleted
  // stays gone, and a row the user renamed (also while the PATCH is in
  // flight, as the rename sets the title at once) keeps the user's title.
  const applyTitle = React.useCallback((id: string, title: string, cutTitle: string) => {
    setConversations((prev) => {
      if (!prev.some((row) => row.id === id && row.title === cutTitle)) return prev;
      replacedCutTitles.current.set(id, cutTitle);
      return prev.map((row) => (row.id === id ? { ...row, title } : row));
    });
    announce();
  }, [announce]);

  const reloadTitle = React.useCallback(
    async (id: string, cutTitle: string) => {
      const detail = await getConversation(id);
      if (!detail || !detail.title || detail.title === cutTitle) return false;
      applyTitle(id, detail.title, cutTitle);
      return true;
    },
    [applyTitle],
  );

  const markSeen = markSeenShared;
  const markUnread = markUnreadShared;

  const resync = React.useCallback(() => {
    void refresh(lastParams.current);
    announce();
  }, [refresh, announce]);

  const unreadIds = React.useMemo(() => {
    const out = new Set<string>();
    for (const row of conversations) {
      const seen = latest(row.lastSeenAt, lastSeen[row.id]);
      const mark = markedUnread.get(row.id);
      const marked = mark !== undefined && !marksInRows.has(mark);
      if (marked || seen === null || new Date(row.updatedAt).getTime() > seen) out.add(row.id);
    }
    return out;
  }, [conversations, lastSeen, markedUnread, marksInRows]);

  const serverActivity = React.useMemo<ChatActivityIds>(() => {
    const busy = new Set<string>();
    const waiting = new Set<string>();
    for (const row of conversations) {
      if (row.activity === "working") busy.add(row.id);
      else if (row.activity === "waiting") waiting.add(row.id);
    }
    return { busy, waiting };
  }, [conversations]);

  return {
    conversations,
    loading,
    loadFailed,
    swapping,
    activeId,
    unreadIds,
    serverActivity,
    setActiveId,
    refresh,
    rename,
    togglePin,
    setArchived,
    regenerateTitle,
    setWorkspace,
    setEnvironment,
    noteWorkspace,
    remove,
    upsertFromMeta,
    applyTitle,
    reloadTitle,
    markSeen,
    markUnread,
    resync,
  };
}
