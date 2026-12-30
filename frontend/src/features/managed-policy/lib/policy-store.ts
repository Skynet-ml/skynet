import { engineCall } from "@/features/local-engine";
import type { ManagedPolicySummary } from "@/features/local-engine/types";
import { engineReady, PROVIDERS_CHANGED_EVENT } from "@/features/local-runtime";
import { putUpkeepSwitch } from "@/shared/lib/api";
import { setDevicePrefs, type DevicePrefs } from "@/shared/lib/device-prefs";
import { isLocalMode } from "@/shared/lib/runtime-env";

const listeners = new Set<() => void>();
let policy: ManagedPolicySummary | null = null;
let reading: Promise<void> | null = null;

/** Skynet keeps its own copy of these settings, so the copy must follow what the organization chose. */
function follow({ values }: ManagedPolicySummary): void {
  const prefs: Partial<DevicePrefs> = {};
  if (typeof values.promptSuggestionsEnabled === "boolean") prefs.suggestions = values.promptSuggestionsEnabled;
  if (typeof values.backgroundCompactionEnabled === "boolean") prefs.compactInBackground = values.backgroundCompactionEnabled;
  // The second name is the older switch; its two sides both compact.
  const idle = values.idleCompaction ?? values.compactIdleThreads;
  if (idle !== undefined) prefs.compactIdle = idle !== "off";
  // An organization can only turn the usage data off.
  if (values.telemetryTier === "off") prefs.localUsageData = "off";
  if (Object.keys(prefs).length) setDevicePrefs(prefs);
  // The engine enforces its own value, so a failed copy only leaves a wrong switch position.
  const awake = values.keepAwakeWhileAgentsWork;
  if (typeof awake === "boolean") putUpkeepSwitch("keep-awake", awake).catch(() => {});
}

async function read(): Promise<void> {
  if (!(await engineReady())) return;
  try {
    policy = await engineCall<ManagedPolicySummary | null>("managedPolicy", "get");
  } catch {
    // The engine refuses a change of a locked setting also when no row says so.
    return;
  }
  if (policy) follow(policy);
  for (const listener of [...listeners]) listener();
}

const reload = () => {
  reading = read();
};

/** Follow the policy of this computer. It is read one time, and again when the engine finishes its start. */
export function watchPolicy(listener: () => void): () => void {
  if (!isLocalMode()) return () => {};
  if (listeners.size === 0) window.addEventListener(PROVIDERS_CHANGED_EVENT, reload);
  listeners.add(listener);
  if (!reading) reload();
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, reload);
      reading = null;
    }
  };
}

export const currentPolicy = () => policy;

/** As in T3, a lock covers its own path, every path below it and every path above it. */
export function isLocked(locked: readonly string[], path: string): boolean {
  return locked.some((one) => one === path || path.startsWith(`${one}.`) || one.startsWith(`${path}.`));
}
