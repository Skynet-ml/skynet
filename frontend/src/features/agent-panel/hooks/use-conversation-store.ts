"use client";

// Conversation-store hook backing the agent panel's history drawer.
//
// Owns the *index* of conversations (summaries shown in the drawer) plus the
// currently-active conversation id. Loading the full message history is left
// to the panel: when a row is opened, the panel calls ``getConversation``
// directly and seeds its useGeneralistAgent messages from the result.
//
// Mutations (rename / pin / delete) refresh the active list optimistically and
// reconcile against the server response. A failed mutation reverts the
// optimistic edit and surfaces no error toast — the drawer just shows the
// original row again on the next list refetch.
//
// Unread tracking: a localStorage-backed map of conversation_id → last-seen
// ISO timestamp. A row is "unread" when its server ``updated_at`` is newer
// than the local last-seen value (or no last-seen exists). Caller marks a
// conversation seen on pick, on every conversation_meta for the active row,
// and when the shown chat's turn ends or the user leaves it (use-seen-on-leave).

import * as React from "react";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";
import { useIsCurrentSide, useSourceSwap } from "@/shared/hooks/use-source-swap";

import {
  deleteConversation,
  getConversation,
  listConversations,
  patchConversation,
  type ConversationPatch,
  type ConversationSummary,
  type ListConversationsParams,
} from "../lib/conversation-api";
import type { ChatWorkspace } from "../lib/chat-workspace";

const LAST_SEEN_STORAGE_KEY = "app.agent.conversations.lastSeen";

// The panel and the sidebar's Chats view each hold a store. A change in one
// tells the others to read the list again, so both show the same chats.
const CONVERSATIONS_CHANGED_EVENT = "skynet:conversations-changed";

type LastSeenMap = Record<string, string>;

function readLastSeen(): LastSeenMap {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(LAST_SEEN_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      const out: LastSeenMap = {};
      for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
        if (typeof v === "string") out[k] = v;
      }
      return out;
    }
  } catch {
    /* corrupted JSON — fall back to empty */
  }
  return {};
}

function writeLastSeen(map: LastSeenMap): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(LAST_SEEN_STORAGE_KEY, JSON.stringify(map));
  } catch {
    /* storage quota / disabled — silent no-op */
  }
}

// One last-seen map for every store in the tab. The panel and the sidebar
// each hold a store; separate copies would each write their own stale map
// and delete the other's entries.
const NO_LAST_SEEN: LastSeenMap = {};
let lastSeenSnapshot: LastSeenMap | null = null;
const lastSeenListeners = new Set<() => void>();

function subscribeLastSeen(listener: () => void): () => void {
  lastSeenListeners.add(listener);
  return () => lastSeenListeners.delete(listener);
}

function lastSeenNow(): LastSeenMap {
  lastSeenSnapshot ??= readLastSeen();
  return lastSeenSnapshot;
}

function serverLastSeen(): LastSeenMap {
  return NO_LAST_SEEN;
}

// Read storage again before the write, so an entry another tab saved stays.
// The in-memory map fills in only when storage is disabled.
function markSeenShared(id: string): void {
  const next = { ...lastSeenSnapshot, ...readLastSeen(), [id]: new Date().toISOString() };
  writeLastSeen(next);
  lastSeenSnapshot = next;
  for (const listener of lastSeenListeners) listener();
}

export interface ConversationStoreState {
  conversations: ConversationSummary[];
  loading: boolean;
  /** A Local/Web switch is in progress: the listed chats belong to the other side. */
  swapping: boolean;
  activeId: string | null;
  unreadIds: ReadonlySet<string>;
  setActiveId: (id: string | null) => void;
  refresh: (params?: ListConversationsParams) => Promise<void>;
  rename: (id: string, title: string) => Promise<void>;
  togglePin: (id: string, pinned: boolean) => Promise<void>;
  /** Bind a chat to a repository or folder, or clear it with null. Resolves false when the save fails. */
  setWorkspace: (id: string, workspace: ChatWorkspace | null) => Promise<boolean>;
  remove: (id: string) => Promise<boolean>;
  upsertFromMeta: (id: string, title: string) => void;
  /** Set a model title, only on a listed row that still shows ``cutTitle``. */
  applyTitle: (id: string, title: string, cutTitle: string) => void;
  /** Read a chat's saved title again, when its stream closed before the model title came.
   *  Resolves true when the model title is there. */
  reloadTitle: (id: string, cutTitle: string) => Promise<boolean>;
  markSeen: (id: string) => void;
  /** Read the list again here and in every other store, as after a saved reply. */
  resync: () => void;
}

export interface UseConversationStoreArgs {
  enabled: boolean;
}

export function useConversationStore(args: UseConversationStoreArgs): ConversationStoreState {
  const { enabled } = args;
  const [conversations, setConversations] = React.useState<ConversationSummary[]>([]);
  const [loading, setLoading] = React.useState(false);
  const [activeId, setActiveId] = React.useState<string | null>(null);
  const lastSeen = React.useSyncExternalStore(subscribeLastSeen, lastSeenNow, serverLastSeen);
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
      setLoading(true);
      const rows = await listConversations(params);
      if (!isCurrentSide(web) || seq !== listSeq.current) return;
      setLoading(false);
      // A list that left before a model title came back still holds the cut
      // title; keep the model title on those rows.
      if (rows !== null) {
        // A row past its cut title ends the guard, so a later rename back to
        // that text (also from another tab) shows.
        for (const row of rows) {
          if (replacedCutTitles.current.get(row.id) !== row.title) replacedCutTitles.current.delete(row.id);
        }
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
      const replacedCut = replacedCutTitles.current.get(id);
      replacedCutTitles.current.delete(id);
      const prevTitle = conversations.find((row) => row.id === id)?.title;
      setConversations((rows) =>
        rows.map((row) => (row.id === id ? { ...row, title: trimmed } : row)),
      );
      const patch: ConversationPatch = { title: trimmed };
      const updated = await patchConversation(id, patch);
      if (updated) {
        applyPatch(updated);
        announce();
        return;
      }
      // The server may have saved a model title while the rename was in
      // flight, so the earlier title can be stale: read the saved one, and
      // undo only this row's edit.
      if (replacedCut !== undefined) replacedCutTitles.current.set(id, replacedCut);
      const detail = await getConversation(id);
      const restored = detail?.title || prevTitle;
      if (restored === undefined) return;
      setConversations((rows) =>
        rows.map((row) => (row.id === id && row.title === trimmed ? { ...row, title: restored } : row)),
      );
    },
    [conversations, applyPatch, announce],
  );

  const togglePin = React.useCallback(
    async (id: string, pinned: boolean) => {
      const prevRows = conversations;
      setConversations((rows) =>
        rows.map((row) => (row.id === id ? { ...row, pinned } : row)),
      );
      const updated = await patchConversation(id, { pinned });
      if (updated) {
        applyPatch(updated);
        announce();
      } else {
        setConversations(prevRows);
      }
    },
    [conversations, applyPatch, announce],
  );

  const setWorkspace = React.useCallback(
    async (id: string, workspace: ChatWorkspace | null) => {
      const prevRows = conversations;
      setConversations((rows) =>
        rows.map((row) => (row.id === id ? { ...row, workspace } : row)),
      );
      const updated = await patchConversation(id, { workspace });
      if (updated) {
        applyPatch(updated);
        announce();
      } else {
        setConversations(prevRows);
      }
      return updated !== null;
    },
    [conversations, applyPatch, announce],
  );

  const remove = React.useCallback(
    async (id: string) => {
      const prevRows = conversations;
      setConversations((rows) => rows.filter((row) => row.id !== id));
      const ok = await deleteConversation(id);
      if (ok) announce();
      else setConversations(prevRows);
      return ok;
    },
    [conversations, announce],
  );

  const upsertFromMeta = React.useCallback((id: string, title: string) => {
    setConversations((prev) => {
      // Read in the updater: ``applyTitle`` writes the map in its own updater,
      // which runs only when React processes the queue.
      const stale = replacedCutTitles.current.get(id) === title;
      const existing = prev.find((row) => row.id === id);
      const now = new Date().toISOString();
      if (existing) {
        // Conversation already in the index — just bump updated_at so it
        // floats to the top after the next sort.
        return prev.map((row) =>
          row.id === id ? { ...row, updatedAt: now, title: stale ? row.title : title } : row,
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

  const resync = React.useCallback(() => {
    void refresh(lastParams.current);
    announce();
  }, [refresh, announce]);

  const unreadIds = React.useMemo(() => {
    const out = new Set<string>();
    for (const row of conversations) {
      const seen = lastSeen[row.id];
      if (!seen || new Date(row.updatedAt).getTime() > new Date(seen).getTime()) {
        out.add(row.id);
      }
    }
    return out;
  }, [conversations, lastSeen]);

  return {
    conversations,
    loading,
    swapping,
    activeId,
    unreadIds,
    setActiveId,
    refresh,
    rename,
    togglePin,
    setWorkspace,
    remove,
    upsertFromMeta,
    applyTitle,
    reloadTitle,
    markSeen,
    resync,
  };
}
