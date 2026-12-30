import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { ReviewGuideSettings } from "@/features/local-engine/types";
import { PROVIDERS_CHANGED_EVENT } from "@/features/local-runtime";

let known: ReviewGuideSettings | null = null;
const listeners = new Set<() => void>();
const tell = (next: ReviewGuideSettings) => {
  known = next;
  for (const listener of [...listeners]) listener();
};
let turn = 0;

/** Reads what the engine has. Fails while the engine is off. */
export async function readGuideSettings(): Promise<void> {
  const now = ++turn;
  const next = await engineCall<ReviewGuideSettings>("reviewGuides", "settings");
  if (now === turn) tell(next);
}

/** Shows the change at once. False when the engine did not save it. */
export async function changeGuideSettings(change: Partial<ReviewGuideSettings>): Promise<boolean> {
  const last = known;
  const now = ++turn;
  if (last) tell({ ...last, ...change });
  try {
    const next = await engineCall<ReviewGuideSettings>("reviewGuides", "changeSettings", change);
    if (now === turn) tell(next);
    return true;
  } catch {
    if (now === turn && last) tell(last);
    return false;
  }
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

/** The settings of the guides; null until the engine gave them. */
export const useGuideSettings = () =>
  React.useSyncExternalStore(
    subscribe,
    () => known,
    () => null,
  );

/** The user turned guides on. They are off by default, and a failed read counts as off. */
export function useGuidesOn(): boolean {
  React.useEffect(() => {
    const read = () => void readGuideSettings().catch(() => {});
    read();
    // It also comes when the engine finishes its start.
    window.addEventListener(PROVIDERS_CHANGED_EVENT, read);
    return () => window.removeEventListener(PROVIDERS_CHANGED_EVENT, read);
  }, []);
  return useGuideSettings()?.enabled ?? false;
}
