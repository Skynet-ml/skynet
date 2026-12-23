/*
 * The user's schedules, read from the server once for every card, strip and
 * list on the page. A read every few seconds runs only while something shows
 * them and at least one can still change.
 */

import * as React from "react";

import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";

import type { ChatSchedule, ScheduleLimits } from "./chat-schedules";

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
}

const stores: Record<ApiSource, Store> = {
  local: { state: EMPTY, listeners: new Set(), timer: null, writes: 0 },
  hosted: { state: EMPTY, listeners: new Set(), timer: null, writes: 0 },
};

function publish(store: Store, state: SchedulesState) {
  store.state = state;
  for (const listener of store.listeners) listener();
}

async function read(source: ApiSource): Promise<void> {
  const store = stores[source];
  const sent = store.writes;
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
  const live = store.state.schedules?.some((s) => s.status === "active" || s.running);
  store.timer = setTimeout(
    () => {
      // A hidden tab reads nothing; the next visible tick catches up.
      if (document.hidden) plan(source);
      else void refreshSchedules(source);
    },
    live ? POLL_MS : IDLE_POLL_MS,
  );
}

/** Read the schedules again now. */
export async function refreshSchedules(source: ApiSource): Promise<void> {
  await read(source);
  plan(source);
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
  method: "POST" | "PATCH" | "DELETE",
  path: string,
  body?: ScheduleLimits,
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

export type ScheduleAction = "pause" | "resume" | "stop";

/** Pause, resume or stop a schedule. Stop also ends the turn that runs now. */
export async function actOnSchedule(
  source: ApiSource,
  id: string,
  action: ScheduleAction,
): Promise<void> {
  replace(source, id, await send(source, "POST", `/${encodeURIComponent(id)}/${action}`));
}

/** Change or remove limits; an absent field stays as it is. */
export async function changeScheduleLimits(
  source: ApiSource,
  id: string,
  limits: ScheduleLimits,
): Promise<void> {
  replace(source, id, await send(source, "PATCH", `/${encodeURIComponent(id)}`, limits));
}

/** Delete a schedule and end the turn that runs now. */
export async function deleteSchedule(source: ApiSource, id: string): Promise<void> {
  await send(source, "DELETE", `/${encodeURIComponent(id)}`);
  replace(source, id, null);
}

/** Show the server's answer at once; the next read confirms it. */
function replace(source: ApiSource, id: string, next: ChatSchedule | null) {
  const store = stores[source];
  store.writes += 1;
  const schedules = (store.state.schedules ?? []).flatMap((s) =>
    s.id !== id ? [s] : next ? [next] : [],
  );
  publish(store, { ...store.state, schedules });
  plan(source);
}
