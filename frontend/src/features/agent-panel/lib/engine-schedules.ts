/** The scheduled tasks of the local chat engine. Every view shares one stream. */
import * as React from "react";

import { engineCall, keepEngineWatch } from "@/features/local-engine";
import type { ScheduledTaskInfo, ScheduledTaskList } from "@/features/local-engine/types";
import type { ApiSource } from "@/shared/lib/api-route";
import { isLocalMode } from "@/shared/lib/runtime-env";

export interface EngineSchedules {
  /** `none`: no engine here, so there is nothing to show. */
  readonly state: "none" | "loading" | "failed" | "ready";
  readonly list: ScheduledTaskList | null;
}

const NONE: EngineSchedules = { state: "none", list: null };
const LOADING: EngineSchedules = { state: "loading", list: null };

const listeners = new Set<() => void>();
let now: EngineSchedules = LOADING;
let stop: (() => void) | null = null;
let ended = false;

function set(next: EngineSchedules) {
  now = next;
  for (const each of [...listeners]) each();
}

function start() {
  // The stream ended, so this caller opens a new one.
  if (ended) {
    stop?.();
    stop = null;
    ended = false;
  }
  stop ??= keepEngineWatch<ScheduledTaskList>(
    "schedules",
    "watch",
    [],
    (list) => {
      ended = false;
      set({ state: "ready", list });
    },
    (error) => {
      // The stream opens again by itself after a lost connection; the last list stays until then.
      if (error.code === "disconnected" && error.reason !== "off" && error.reason !== "failed") return;
      ended = true;
      set(error.reason === "off" ? NONE : { state: "failed", list: null });
    },
  );
}

function subscribe(cb: () => void): () => void {
  listeners.add(cb);
  start();
  return () => {
    listeners.delete(cb);
    if (listeners.size > 0) return;
    stop?.();
    stop = null;
    now = LOADING;
  };
}

/** Read the tasks again after a failure. */
export function retryEngineSchedules(): void {
  stop?.();
  stop = null;
  set(LOADING);
  start();
}

const nothing = () => () => {};

/** The engine's tasks on this Mac. The hosted app and a remote chat have none. */
export function useEngineSchedules(source: ApiSource): EngineSchedules {
  const here = source === "local" && isLocalMode();
  return React.useSyncExternalStore(
    here ? subscribe : nothing,
    () => (here ? now : NONE),
    () => NONE,
  );
}

/** The tasks that run in a chat, or that its agent made. */
export function tasksOfChat(tasks: readonly ScheduledTaskInfo[], chatId: string): ScheduledTaskInfo[] {
  return tasks.filter((task) => task.chatId === chatId || task.createdInChatId === chatId);
}

export const setTaskEnabled = (id: string, enabled: boolean) =>
  engineCall<void>("schedules", "setEnabled", id, enabled);
export const runTaskNow = (id: string) => engineCall<void>("schedules", "runNow", id);
export const removeTask = (id: string) => engineCall<void>("schedules", "remove", id);
