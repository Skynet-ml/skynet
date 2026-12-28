"use client";

// A hosted chat's optimization runs live on the hosted account. The Background
// tasks tab reads them through the local hosted proxy. One poll serves every
// reader of the same chat, so the tab label and body do not read twice.

import * as React from "react";

import { parseSourceKey } from "@/shared/lib/api-route";

import { listChatRuns, type ChatRun } from "../lib/api";
import { isActiveRun, JOBS_IDLE_POLL_MS, JOBS_POLL_MS, orderItems } from "./use-artifact-jobs";

/** A chat's runs and how their reads went. */
export interface HostedChatRuns {
  /** Active first, then newest first. */
  runs: ChatRun[];
  /** A read succeeded, so an empty list means the chat has no runs. */
  loaded: boolean;
  /** The last read failed. */
  error: boolean;
}

interface Entry {
  state: HostedChatRuns;
  listeners: Set<() => void>;
  timer: number | null;
  reads: number;
}

const entries = new Map<string, Entry>();
const UNREAD: HostedChatRuns = { runs: [], loaded: false, error: false };
// A local chat has no hosted runs to read, so its empty list is final.
const NO_CHAT: HostedChatRuns = { runs: [], loaded: true, error: false };

function read(id: string): void {
  const entry = entries.get(id);
  if (!entry) return;
  const sent = ++entry.reads;
  const settle = (state: () => HostedChatRuns) => {
    if (entries.get(id) !== entry || sent !== entry.reads) return;
    entry.state = state();
    for (const listener of entry.listeners) listener();
    schedule(id);
  };
  void listChatRuns(id, "hosted").then(
    (runs) => settle(() => ({ runs: orderItems(runs, isActiveRun), loaded: true, error: false })),
    // A failed read keeps the last list; the next tick tries again.
    () => settle(() => ({ ...entry.state, error: true })),
  );
}

function schedule(id: string): void {
  const entry = entries.get(id);
  if (!entry) return;
  if (entry.timer !== null) window.clearTimeout(entry.timer);
  const wait = entry.state.runs.some(isActiveRun) ? JOBS_POLL_MS : JOBS_IDLE_POLL_MS;
  entry.timer = window.setTimeout(() => {
    entry.timer = null;
    // A hidden browser tab reads nothing until it shows again.
    if (document.hidden) schedule(id);
    else read(id);
  }, wait);
}

function subscribe(id: string, listener: () => void): () => void {
  let entry = entries.get(id);
  if (!entry) {
    entry = { state: UNREAD, listeners: new Set(), timer: null, reads: 0 };
    entries.set(id, entry);
    read(id);
  }
  entry.listeners.add(listener);
  return () => {
    const current = entries.get(id);
    if (!current) return;
    current.listeners.delete(listener);
    if (current.listeners.size > 0) return;
    if (current.timer !== null) window.clearTimeout(current.timer);
    entries.delete(id);
  };
}

/** Read a hosted chat's runs again now, after a stop. */
export function refreshHostedChatRuns(chatKey: string | null): void {
  if (!chatKey) return;
  const { source, id } = parseSourceKey(chatKey);
  if (source === "hosted") read(id);
}

/**
 * Hold a hosted chat's optimization runs, active first, then newest first.
 *
 * Args:
 *   chatKey: The chat's source key; a local chat or null reads nothing.
 *
 * Returns:
 *   The runs and how their reads went; a loaded empty list for a local chat.
 */
export function useHostedChatRuns(chatKey: string | null): HostedChatRuns {
  const parsed = chatKey ? parseSourceKey(chatKey) : null;
  const id = parsed?.source === "hosted" ? parsed.id : null;
  const sub = React.useCallback((listener: () => void) => (id ? subscribe(id, listener) : () => {}), [id]);
  return React.useSyncExternalStore(
    sub,
    () => (id ? (entries.get(id)?.state ?? UNREAD) : NO_CHAT),
    () => (id ? UNREAD : NO_CHAT),
  );
}
