import { PROVIDERS_CHANGED_EVENT } from "@/features/local-runtime";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { readSetups, SETUP_CLIS, subscribeSetups } from "../hooks/use-local-cli-usage";
import { updateId, type CliUpdate, type CliUpdateProgress } from "./cli-update";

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
  /** A check ended, also when it failed: a version that is still missing is unknown. */
  checked: boolean;
  progress: Readonly<Record<string, CliUpdateProgress>>;
}

const EMPTY: UpdateState = { updates: [], checked: false, progress: {} };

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
  answered = false;
  check = null;
  lastCheck += 1;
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

// The newest running check. Only its answer counts, so each check has a number.
let check: Promise<void> | null = null;
let lastCheck = 0;
// A check answered for the CLIs that are installed now. A CLI without a version is part of that answer.
let answered = false;

function startCheck(): Promise<void> {
  const number = ++lastCheck;
  check = (async () => {
    try {
      const { updates } = await request<{ updates: CliUpdate[] }>("updates", "GET");
      if (number !== lastCheck) return;
      answered = true;
      const known = new Map(state.updates.map((item) => [item.id, item.current]));
      // A CLI that did not tell its version this time still has the last known one.
      set({
        ...state,
        updates: updates.map((item) => ({ ...item, current: item.current ?? known.get(item.id) ?? null })),
      });
    } catch {
      // The backend answers with "unknown" when a check fails; here it did not answer at all.
    } finally {
      if (number === lastCheck) {
        check = null;
        if (!state.checked) set({ ...state, checked: true });
      }
    }
  })();
  return check;
}

/**
 * Check each installed CLI for a newer version. A failed request keeps the last answer.
 * Calls during a check share it, because each check starts every CLI.
 */
export function refreshUpdates(): Promise<void> {
  return check ?? startCheck();
}

/** Check the installed CLIs, unless the store already has the answer for them. */
export function loadUpdates(): Promise<void> {
  return answered ? Promise.resolve() : refreshUpdates();
}

/** Check again after the installed CLIs changed. A check that started before the change does not count. */
export function recheckUpdates(): Promise<void> {
  answered = false;
  return startCheck();
}

// A setup changes the installed CLIs when its install ends. A sign-in shows a CLI that the last
// answer can miss, such as one that the user installed in a terminal.
let lastSetups = readSetups();
subscribeSetups(() => {
  const before = lastSetups;
  lastSetups = readSetups();
  const changed = SETUP_CLIS.some((cli) => {
    const [old, now] = [before[cli], lastSetups[cli]];
    if (old.step === "installing" && now.step === "signing_in") return true;
    const signedIn = old.folder !== null && old.folder !== "signed_in" && now.folder === "signed_in";
    return signedIn && !state.updates.find((item) => item.id === updateId(cli))?.current;
  });
  if (changed) void recheckUpdates();
});

/** Forget how an update ended. A running update stays. */
export function clearUpdateResult(id: string) {
  if (!state.progress[id] || state.progress[id].status === "running") return;
  const progress = { ...state.progress };
  delete progress[id];
  set({ ...state, progress });
}

const startedAt = new Map<string, number>();

/** When the update of a CLI began (`Date.now()`), often before the panel that shows it opened; null when unknown. */
export const updateStartedAt = (id: string) => startedAt.get(id) ?? null;

/** Update one CLI and follow it to its end. A second call during the update does nothing. */
export async function runUpdate(id: string): Promise<void> {
  if (state.progress[id]?.status === "running") return;
  startedAt.set(id, Date.now());
  setProgress(id, { ...FAILED, status: "running" });
  const path = `providers/${encodeURIComponent(id)}/update`;
  let progress: CliUpdateProgress;
  try {
    progress = await request<CliUpdateProgress>(path, "POST");
  } catch {
    setProgress(id, FAILED);
    return;
  }
  // Bytes in the first answer: the backend was already updating this CLI, for example before a page reload.
  if (progress.bytes !== null) startedAt.delete(id);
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
    // A check during the update can miss the CLI, so its entry can be absent.
    const { version } = progress;
    const old = state.updates.find((item) => item.id === id) ?? {
      id,
      current: null,
      latest: version,
      automatic: false,
      manual: null,
    };
    set({
      ...state,
      updates: [
        ...state.updates.filter((item) => item.id !== id),
        { ...old, current: version ?? old.current, status: "current" },
      ],
    });
  }
  setProgress(id, known ? progress : FAILED);
  if (progress.status === "busy") return;
  // The new version can have other models and another sign-in state.
  window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
  // A check that started before the end can still answer with the old version.
  await recheckUpdates();
}
