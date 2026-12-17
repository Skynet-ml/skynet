"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";

import {
  ChatDraftSync,
  SETUP_DRAFT_SAVE_DELAY_MS,
  SETUP_DRAFT_WRITE_TIMEOUT_MS,
  SETUP_LOCK_RENEW_MS,
  SETUP_OPEN_RETRY_MS,
  SETUP_REMOVE_RETRY_MS,
  SETUP_SAVE_RETRY_MS,
  SETUP_SAVE_TRIES,
  openChatDraft,
  openedDraft,
  retryDelay,
  tabWriterId,
  type ChatDraftServer,
  type LockView,
} from "../lib/setup-draft-sync";
import type { WizardV2State } from "../lib/wizard-v2";

/** The waits of the draft sync; tests make them short. */
export interface ChatDraftTiming {
  saveDelayMs: number;
  saveRetryMs: number;
  openRetryMs: number;
  removeRetryMs: number;
  /** The time limit of each server call. */
  callTimeoutMs: number;
}

const TIMING: ChatDraftTiming = {
  saveDelayMs: SETUP_DRAFT_SAVE_DELAY_MS,
  saveRetryMs: SETUP_SAVE_RETRY_MS,
  openRetryMs: SETUP_OPEN_RETRY_MS,
  removeRetryMs: SETUP_REMOVE_RETRY_MS,
  callTimeoutMs: SETUP_DRAFT_WRITE_TIMEOUT_MS,
};

/**
 * Whether a launch can submit the screen's setup now. "changed": the newer
 * draft has another repository or other files, so the screen's checks of
 * them must run again before a launch.
 */
export type LaunchReady = "ready" | "changed" | "syncing" | "failed";

// Object keys in sorted order, so two equal setups compare equal.
const stableJson = (value: unknown) =>
  JSON.stringify(value, (_key, part: unknown) =>
    part && typeof part === "object" && !Array.isArray(part)
      ? Object.fromEntries(Object.entries(part).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)))
      : part,
  );

/** The fields that the screen checks before a launch: the repository and the files. */
const launchInputs = ({ task, workspace }: WizardV2State) =>
  stableJson([
    task.repo,
    workspace.runCode,
    workspace.metricCode,
    workspace.files,
    workspace.deleted,
  ]);

/** What `useChatDraft` reads from the wizard. */
export interface ChatDraftInput {
  /** The draft calls: the API client in the app, a fake in tests. */
  server: ChatDraftServer;
  /** The chat that owns the setup; null keeps the setup in memory. */
  conversationId: string | null;
  accountId: string;
  /** The setup on screen. */
  state: WizardV2State;
  /**
   * Show a draft from the server. `fromAgent` is true on the chat's first
   * load when the agent made the draft and the page has no edit yet.
   */
  loadDraft: (state: WizardV2State, fromAgent?: boolean) => void;
  /** The user or the agent changed the setup; only then does it save. */
  editedRef: RefObject<boolean>;
  /** The run started, so no save may bring the draft back. */
  submittedRef: RefObject<boolean>;
  /**
   * Counts the agent's draft writes that send no field to this page, such as
   * a start (SKY-1164). A new count reads the chat's draft.
   */
  serverWrites?: number;
  timing?: ChatDraftTiming;
}

/** The chat draft's state for the page, and the calls on it. */
export interface ChatDraft {
  lock: LockView | null;
  conflict: boolean;
  /** The first lock and load ended. */
  synced: boolean;
  /** Saves failed and stopped trying until the next edit. */
  saveFailed: boolean;
  /** The server holds a draft for this chat, as this page last read or saved it. */
  stored: boolean;
  reloadDraft: () => void;
  takeOver: () => void;
  /**
   * Delete the draft after the run started. `afterOwnLaunch` is true when
   * this page's launch (after `prepareLaunch`) started the run, else the
   * agent's launch did.
   */
  remove: (afterOwnLaunch?: boolean) => void;
  /**
   * The agent wrote the setup and saved it on the server itself: read its
   * revision after this render, so the next save does not meet a conflict.
   */
  noteAgentWrite: () => void;
  /** Show the server's newest draft before a launch, with the page's unsent fields. */
  prepareLaunch: () => Promise<LaunchReady>;
}

// The deletes after a launch, by account. A launch moves the page on while
// the agent's turn still holds the lease, so a delete outlives its page and
// keeps its bounded tries; only a change of account stops it.
const removes = new Map<AbortController, string>();

/**
 * Stop the deletes that another account started.
 *
 * Args:
 *   accountId: The signed-in account.
 */
function stopRemovesOfOtherAccounts(accountId: string): void {
  for (const [stop, account] of removes) {
    if (account === accountId) continue;
    stop.abort();
    removes.delete(stop);
  }
}

// The chats whose setup a mounted wizard syncs, with the number of wizards.
// That wizard deletes its own draft after the agent's launch, so the root
// listener leaves those chats alone and no chat gets two deletes.
const shownChats = new Map<string, number>();

/**
 * Delete the draft of a chat whose run the agent started, when no wizard
 * shows that chat. The delete keeps the lease rules and tries of a wizard's
 * own delete after the agent's launch.
 *
 * Args:
 *   server: The draft calls.
 *   conversationId: The chat whose run started.
 *   accountId: The signed-in account.
 *
 * Returns:
 *   The delete, or null when a mounted wizard deletes the draft itself.
 */
export function removeAgentLaunchedDraft(
  server: ChatDraftServer,
  conversationId: string,
  accountId: string,
): Promise<boolean> | null {
  if (shownChats.has(conversationId)) return null;
  stopRemovesOfOtherAccounts(accountId);
  const sync = new ChatDraftSync(server, conversationId, accountId, tabWriterId());
  const stop = new AbortController();
  removes.set(stop, accountId);
  return sync.remove(stop.signal).finally(() => removes.delete(stop));
}

/**
 * Keep a chat's setup in step with its server draft (SKY-1148): load it once
 * the chat exists, save each pause after an edit, hold the edit lease while
 * the tab is visible, and stop on a newer draft. A change that no save sent
 * yet goes out on a chat switch, an unmount and a closing page.
 *
 * Args:
 *   input: The chat, the setup on screen and the wizard's callbacks.
 *
 * Returns:
 *   The draft's state and the calls on it.
 */
export function useChatDraft({
  server,
  conversationId,
  accountId,
  state,
  loadDraft,
  editedRef,
  submittedRef,
  serverWrites = 0,
  timing = TIMING,
}: ChatDraftInput): ChatDraft {
  const { saveDelayMs, saveRetryMs, openRetryMs, removeRetryMs, callTimeoutMs } = timing;
  const syncRef = useRef<ChatDraftSync | null>(null);
  const stateRef = useRef(state);
  // The setup before its first edit: an edit made during the first load joins
  // the chat's draft from it. A chat that got its id after the mount has none,
  // so its setup saves over whole.
  const cleanRef = useRef<WizardV2State | null>(conversationId === null ? null : state);
  useLayoutEffect(() => {
    stateRef.current = state;
    if (!editedRef.current && cleanRef.current !== null) cleanRef.current = state;
  });
  // The state the server holds from this page; a change from it starts a save.
  const savedStateRef = useRef<WizardV2State | null>(null);
  // The revision the last prepareLaunch read; a launch from this page runs from it.
  const launchRef = useRef<{ sync: ChatDraftSync; revision: number } | null>(null);
  const [syncedChat, setSyncedChat] = useState<string | null>(null);
  const [lock, setLock] = useState<LockView | null>(null);
  const [conflict, setConflict] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);
  const [stored, setStored] = useState(false);
  const failuresRef = useRef(0);
  // The state whose saves failed; a new edit starts the count again.
  const failedStateRef = useRef<WizardV2State | null>(null);
  // A save that met a lease this page then got back, or that failed, runs again.
  const [saveTries, setSaveTries] = useState(0);
  const synced = syncedChat !== null && syncedChat === conversationId;
  const syncedRef = useRef(synced);
  useLayoutEffect(() => {
    syncedRef.current = synced;
  });

  const flush = useCallback(
    (sync: ChatDraftSync, keepalive: boolean) => {
      if (!editedRef.current || submittedRef.current) return;
      if (sync.lock !== "edit" || sync.stale) return;
      const now = stateRef.current;
      if (now === savedStateRef.current) return;
      // A closing page cannot wait for a save in flight to answer first.
      if (keepalive) {
        sync.sendNow(now);
        return;
      }
      void sync.save(now).then((result) => {
        if (result === "saved" && syncRef.current === sync) savedStateRef.current = now;
      });
    },
    [editedRef, submittedRef],
  );

  useEffect(() => {
    stopRemovesOfOtherAccounts(accountId);
    setLock(null);
    setConflict(false);
    setSyncedChat(null);
    setSaveFailed(false);
    setStored(false);
    failuresRef.current = 0;
    if (!conversationId) return;
    const sync = new ChatDraftSync(
      server,
      conversationId,
      accountId,
      tabWriterId(),
      removeRetryMs,
      callTimeoutMs,
    );
    syncRef.current = sync;
    shownChats.set(conversationId, (shownChats.get(conversationId) ?? 0) + 1);
    const controller = new AbortController();
    void openChatDraft(sync, controller.signal, openRetryMs).then((opened) => {
      if (!opened || syncRef.current !== sync) return;
      setLock(opened.lock);
      // A setup the user or the agent made before the chat existed (a blank
      // chat, a clone) saves over.
      const { load, saved } = openedDraft(
        opened.server,
        editedRef.current,
        stateRef.current,
        cleanRef.current,
      );
      savedStateRef.current = saved;
      setStored(opened.server !== null);
      if (load) loadDraft(load, opened.agentMade && !editedRef.current);
      setSyncedChat(conversationId);
    });
    // A closing page runs no timer and no unmount, so its last edit goes out now.
    const hide = () => flush(sync, true);
    window.addEventListener("pagehide", hide);
    return () => {
      controller.abort();
      window.removeEventListener("pagehide", hide);
      flush(sync, false);
      if (syncRef.current === sync) syncRef.current = null;
      const shown = (shownChats.get(conversationId) ?? 1) - 1;
      if (shown > 0) shownChats.set(conversationId, shown);
      else shownChats.delete(conversationId);
    };
  }, [
    server,
    conversationId,
    accountId,
    loadDraft,
    flush,
    editedRef,
    openRetryMs,
    removeRetryMs,
    callTimeoutMs,
  ]);

  // Read the newer draft, and keep the fields this page changed since its last save.
  const reloadDraft = useCallback(() => {
    const sync = syncRef.current;
    if (!sync) return;
    sync
      .reload(() => stateRef.current, savedStateRef.current)
      .then((joined) => {
        if (syncRef.current !== sync) return;
        setConflict(false);
        savedStateRef.current = sync.sent;
        setStored(sync.sent !== null);
        if (joined) loadDraft(joined);
      })
      .catch(() => undefined);
  }, [loadDraft]);
  const renewLock = useCallback(
    (takeOver: boolean) => {
      const sync = syncRef.current;
      if (!sync) return;
      const before = sync.lock;
      sync
        .renew(takeOver)
        .then((now) => {
          if (syncRef.current !== sync) return;
          setLock(now);
          // The agent or the other tab may have saved meanwhile: show its draft before any edit.
          if (before !== null && before !== "edit" && now === "edit") reloadDraft();
        })
        .catch(() => undefined);
    },
    [reloadDraft],
  );
  useEffect(() => {
    if (!synced) return;
    const renew = () => {
      if (document.visibilityState === "visible") renewLock(false);
    };
    const timer = window.setInterval(renew, SETUP_LOCK_RENEW_MS);
    document.addEventListener("visibilitychange", renew);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", renew);
    };
  }, [synced, renewLock]);
  const takeOver = useCallback(() => renewLock(true), [renewLock]);

  useEffect(() => {
    const sync = syncRef.current;
    if (!synced || !sync || lock !== "edit" || conflict) return;
    // Only an edit saves: a chat that is only viewed keeps no draft.
    if (!editedRef.current || submittedRef.current || state === savedStateRef.current) return;
    if (state !== failedStateRef.current) failuresRef.current = 0;
    const failures = failuresRef.current;
    const delay = failures === 0 ? saveDelayMs : retryDelay(failures, saveRetryMs);
    const timer = window.setTimeout(() => {
      void sync.save(state).then((result) => {
        if (syncRef.current !== sync) return;
        if (result === "saved") {
          savedStateRef.current = state;
          setStored(true);
          failuresRef.current = 0;
          setSaveFailed(false);
        } else if (result === "conflict") setConflict(true);
        else if (result === "locked") {
          if (sync.lock === "edit") setSaveTries((tries) => tries + 1);
          else setLock(sync.lock);
        } else if (result === "failed") {
          // A network drop: try again, longer each time; then wait for the next edit.
          failuresRef.current += 1;
          failedStateRef.current = state;
          if (failuresRef.current < SETUP_SAVE_TRIES) setSaveTries((tries) => tries + 1);
          else setSaveFailed(true);
        }
      });
    }, delay);
    return () => window.clearTimeout(timer);
  }, [synced, lock, conflict, state, saveTries, editedRef, submittedRef, saveDelayMs, saveRetryMs]);

  const remove = useCallback(
    (afterOwnLaunch = false) => {
      const sync = syncRef.current;
      if (!sync) return;
      const launch = launchRef.current;
      const launched = afterOwnLaunch && launch?.sync === sync ? launch.revision : null;
      const stop = new AbortController();
      removes.set(stop, accountId);
      void sync.remove(stop.signal, launched).finally(() => removes.delete(stop));
    },
    [accountId],
  );

  // A pulse's writes show in the next render; the read after it counts them
  // as unsent fields, and moves the base revision past the agent's save.
  const [agentWrites, setAgentWrites] = useState(0);
  const noteAgentWrite = useCallback(() => setAgentWrites((count) => count + 1), []);
  useEffect(() => {
    if (agentWrites > 0 && syncedRef.current) reloadDraft();
  }, [agentWrites, reloadDraft]);
  useAgentPulse(serverWrites, noteAgentWrite);

  const prepareLaunch = useCallback(async (): Promise<LaunchReady> => {
    const sync = syncRef.current;
    // A setup with no chat lives only on this page.
    if (!sync) return "ready";
    if (!syncedRef.current) return "syncing";
    try {
      // The agent, or the tab that holds the lease, may have saved after this page's last read.
      const joined = await sync.reload(() => stateRef.current, savedStateRef.current);
      if (syncRef.current !== sync) return "failed";
      setConflict(false);
      savedStateRef.current = sync.sent;
      setStored(sync.sent !== null);
      launchRef.current = { sync, revision: sync.revision };
      if (!joined) return "ready";
      const changed = launchInputs(joined) !== launchInputs(stateRef.current);
      loadDraft(joined);
      return changed ? "changed" : "ready";
    } catch {
      return "failed";
    }
  }, [loadDraft]);

  return {
    lock,
    conflict,
    synced,
    saveFailed,
    stored: synced && stored,
    reloadDraft,
    takeOver,
    remove,
    noteAgentWrite,
    prepareLaunch,
  };
}

/**
 * Run an agent pulse's writes only for pulses after the mount. The agent's
 * shared state outlives a chat switch, so its last pulse must not replay into
 * the next chat's setup.
 *
 * Args:
 *   tick: The agent's pulse count.
 *   apply: Writes the pulse into the setup; it reads the render it ran in.
 */
export function useAgentPulse(tick: number, apply: () => void): void {
  const baseRef = useRef(tick);
  const applyRef = useRef(apply);
  useLayoutEffect(() => {
    applyRef.current = apply;
  });
  useEffect(() => {
    if (tick <= baseRef.current) return;
    applyRef.current();
  }, [tick]);
}
