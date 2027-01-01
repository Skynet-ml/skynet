"use client";

import { useMemo, useSyncExternalStore } from "react";

import { covers, currentPolicy, shownPolicy, watchPolicy } from "../lib/policy-store";
import type { ManagedPolicy } from "../types";

/** The policy of this computer as the engine gives it, or null. */
export const usePolicySummary = () => useSyncExternalStore(watchPolicy, currentPolicy, () => null);

/**
 * The policy that locks one of these engine settings, or null. A path is the engine's own name of the
 * setting, for example `promptSuggestionsEnabled`, or of a limit that is off, for example `limits.telemetry`.
 */
export function useManagedPolicy(...paths: string[]): ManagedPolicy | null {
  const policy = usePolicySummary();
  const key = paths.join(" ");
  return useMemo(
    () => (policy && key.split(" ").some((path) => covers(policy, path)) ? shownPolicy(policy) : null),
    [policy, key],
  );
}
