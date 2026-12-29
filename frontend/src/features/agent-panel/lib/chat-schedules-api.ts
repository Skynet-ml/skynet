/*
 * The user's schedules, read from the server once for every card, strip and
 * list on the page. While something shows them, a read runs every 10 s while
 * one is active, else every 60 s.
 */

import * as React from "react";

import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import type { ScheduleRule } from "@/shared/types/continuous";

import type { ChatSchedule } from "./chat-schedules";

const POLL_MS = 10_000;
// With no active schedule only another device can add one, so a slow read is enough.
const IDLE_POLL_MS = 60_000;

export interface SchedulesState {
  /** Null until the first read answers. */
  schedules: readonly ChatSchedule[] | null;
  /** The last read failed; the schedules are from the read before it. */
  failed: boolean;
}

const EMPTY: SchedulesState = { schedules: null, failed: false };

function scheduleUrl(source: ApiSource, path = ""): string {
  const full = `/chat-schedules${path}`;
  return source === "hosted" ? apiUrl(full, "hosted") : `${getRuntimeEnv().apiUrl}${full}`;
}

interface Store {
  state: SchedulesState;
  listeners: Set<() => void>;
  timer: ReturnType<typeof setTimeout> | null;
  /** A read sent before a write can answer after it; its older rows are dropped. */
  writes: number;
  /** When the first read began. No view waits for the reads after it. */
  began: number | null;
  /** The refresh that starts at the end of this task; all callers until then share it. */
  next: Promise<void> | null;
}

const stores: Record<ApiSource, Store> = {
  local: { state: EMPTY, listeners: new Set(), timer: null, writes: 0, began: null, next: null },
  hosted: { state: EMPTY, listeners: new Set(), timer: null, writes: 0, began: null, next: null },
};

function publish(store: Store, state: SchedulesState) {
  store.state = state;
  for (const listener of store.listeners) listener();
}

async function read(source: ApiSource): Promise<void> {
  const store = stores[source];
  const sent = store.writes;
  store.began ??= Date.now();
  try {
    const res = await fetchWithAuthRetry(scheduleUrl(source), { method: "GET" });
    if (!res.ok) throw new Error(String(res.status));
    const schedules = (await res.json()) as ChatSchedule[];
    if (sent === store.writes) publish(store, { schedules, failed: false });
  } catch {
    if (sent === store.writes) publish(store, { ...store.state, failed: true });
  }
}

function plan(source: ApiSource) {
  const store = stores[source];
  if (store.timer) clearTimeout(store.timer);
  store.timer = null;
  if (store.listeners.size === 0) return;
  const live = store.state.schedules?.some(
    (s) => s.status === "active" || s.running || s.run_waits,
  );
  store.timer = setTimeout(
    () => {
      // A hidden tab reads nothing; the next visible tick catches up.
      if (document.hidden) plan(source);
      else void refreshSchedules(source);
    },
    live ? POLL_MS : IDLE_POLL_MS,
  );
}

/**
 * Read the schedules again now. The cards of one chat mount together, so they
 * share one read. It never shares a read that already runs: that one can miss
 * what the caller waits for.
 */
export function refreshSchedules(source: ApiSource): Promise<void> {
  const store = stores[source];
  store.next ??= Promise.resolve().then(async () => {
    store.next = null;
    await read(source);
    plan(source);
  });
  return store.next;
}

/** When the first read of the schedules of this side began (`Date.now()`), or null before it. */
export function schedulesReadSince(source: ApiSource): number | null {
  return stores[source].began;
}

/** The user's schedules on one side, current while the component is mounted. */
export function useSchedules(source: ApiSource): SchedulesState {
  const subscribe = React.useCallback(
    (listener: () => void) => {
      const store = stores[source];
      store.listeners.add(listener);
      if (store.listeners.size === 1) void refreshSchedules(source);
      return () => {
        store.listeners.delete(listener);
        if (store.listeners.size === 0 && store.timer) {
          clearTimeout(store.timer);
          store.timer = null;
        }
      };
    },
    [source],
  );
  return React.useSyncExternalStore(
    subscribe,
    () => stores[source].state,
    () => EMPTY,
  );
}

async function send(
  source: ApiSource,
  method: "POST" | "PUT" | "DELETE",
  path: string,
  body?: ScheduleRule,
): Promise<ChatSchedule | null> {
  const res = await fetchWithAuthRetry(scheduleUrl(source, path), {
    method,
    ...(body
      ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
      : {}),
  });
  if (!res.ok) {
    // The server says in the user's language why it refused.
    const detail = ((await res.json().catch(() => null)) as { detail?: unknown } | null)?.detail;
    throw new Error(typeof detail === "string" ? detail : "");
  }
  return res.status === 204 ? null : ((await res.json()) as ChatSchedule);
}

/** Send one change of a schedule and show the server's answer at once. */
async function write(
  source: ApiSource,
  id: string,
  ...request: [method: "POST" | "PUT" | "DELETE", path: string, body?: ScheduleRule]
): Promise<void> {
  const store = stores[source];
  try {
    const next = await send(source, ...request);
    store.writes += 1;
    if (store.state.schedules) replace(source, id, next);
    // No list yet, and the read on its way is now too old to show.
    else void refreshSchedules(source);
  } catch (error) {
    // The page was wrong about the schedule, or the change may still have worked.
    store.writes += 1;
    void refreshSchedules(source);
    throw error;
  }
}

export type ScheduleAction = "run" | "pause" | "resume" | "stop";

/** Run now, pause, resume or stop a schedule. Stop also ends the turn that runs now. */
export async function actOnSchedule(
  source: ApiSource,
  id: string,
  action: ScheduleAction,
): Promise<void> {
  await write(source, id, "POST", `/${encodeURIComponent(id)}/${action}`);
}

/** Run the schedule at the times of a new rule; its counts stay. */
export async function changeScheduleTimes(
  source: ApiSource,
  id: string,
  rule: ScheduleRule,
): Promise<void> {
  await write(source, id, "PUT", `/${encodeURIComponent(id)}/schedule`, rule);
}

/** Delete a schedule and end the turn that runs now. */
export async function deleteSchedule(source: ApiSource, id: string): Promise<void> {
  await write(source, id, "DELETE", `/${encodeURIComponent(id)}`);
}

/** Put the server's answer in the list; the next read confirms it. */
function replace(source: ApiSource, id: string, next: ChatSchedule | null) {
  const store = stores[source];
  const known = store.state.schedules ?? [];
  const schedules = known.some((s) => s.id === id)
    ? known.flatMap((s) => (s.id !== id ? [s] : next ? [next] : []))
    : next
      ? [...known, next]
      : known;
  publish(store, { ...store.state, schedules });
  plan(source);
}
