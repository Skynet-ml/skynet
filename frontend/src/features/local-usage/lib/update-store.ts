import { PROVIDERS_CHANGED_EVENT } from "@/features/local-runtime";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import type { CliUpdate, CliUpdateProgress } from "./cli-update";

const POLL_MS = 1_000;
// A few lost answers are normal while the Mac is busy; more mean that the app's backend is gone.
const MAX_LOST_POLLS = 10;

const FAILED: CliUpdateProgress = {
  status: "error",
  bytes: null,
  total: null,
  version: null,
  reason: null,
};

interface UpdateState {
  updates: readonly CliUpdate[];
  progress: Readonly<Record<string, CliUpdateProgress>>;
}

const EMPTY: UpdateState = { updates: [], progress: {} };

// An update outlives the panel, so its progress lives here: a panel that opens again still shows it.
let state = EMPTY;
const listeners = new Set<() => void>();

function set(next: UpdateState) {
  state = next;
  listeners.forEach((listener) => listener());
}

/** Subscribe to store changes, for `useSyncExternalStore`. Returns the unsubscribe function. */
export function subscribeUpdates(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Read the version checks and the updates. */
export const readUpdates = () => state;

/** Empty the store. Each test starts with an empty store, because the store outlives one mounted panel. */
export function resetUpdatesForTests() {
  set(EMPTY);
}

function setProgress(id: string, progress: CliUpdateProgress) {
  set({ ...state, progress: { ...state.progress, [id]: progress } });
}

async function request<T>(path: string, method: "GET" | "POST"): Promise<T> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage/${path}`, { method });
  if (!res.ok) throw new Error(`CLI update request failed: ${res.status}`);
  return (await res.json()) as T;
}

/** Check each installed CLI for a newer version. A failed request keeps the last answer. */
export async function loadUpdates(): Promise<void> {
  try {
    const { updates } = await request<{ updates: CliUpdate[] }>("updates", "GET");
    set({ ...state, updates });
  } catch {
    // The backend answers with "unknown" when a check fails; here it did not answer at all.
  }
}

/** Forget how an update ended. A running update stays. */
export function clearUpdateResult(id: string) {
  if (!state.progress[id] || state.progress[id].status === "running") return;
  const progress = { ...state.progress };
  delete progress[id];
  set({ ...state, progress });
}

/** Update one CLI and follow it to its end. A second call during the update does nothing. */
export async function runUpdate(id: string): Promise<void> {
  if (state.progress[id]?.status === "running") return;
  setProgress(id, { ...FAILED, status: "running" });
  const path = `providers/${encodeURIComponent(id)}/update`;
  let progress: CliUpdateProgress;
  try {
    progress = await request<CliUpdateProgress>(path, "POST");
  } catch {
    setProgress(id, FAILED);
    return;
  }
  let lost = 0;
  while (progress.status === "running" && lost < MAX_LOST_POLLS) {
    setProgress(id, progress);
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    try {
      progress = await request<CliUpdateProgress>(path, "GET");
      lost = 0;
    } catch {
      lost += 1;
    }
  }
  // "idle" means that the backend restarted during the update, so nobody knows how it ended.
  const known = progress.status !== "running" && progress.status !== "idle";
  if (progress.status === "updated") {
    // The next check can be slow or fail; the update itself already tells the installed version.
    const { version } = progress;
    set({
      ...state,
      updates: state.updates.map((item) =>
        item.id === id ? { ...item, current: version ?? item.current, status: "current" } : item,
      ),
    });
  }
  setProgress(id, known ? progress : FAILED);
  if (progress.status === "busy") return;
  // The new version can have other models and another sign-in state.
  window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
  await loadUpdates();
}
