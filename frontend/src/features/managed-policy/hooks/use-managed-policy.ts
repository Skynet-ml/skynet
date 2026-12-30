"use client";

import { useMemo, useSyncExternalStore } from "react";

import { currentPolicy, isLocked, watchPolicy } from "../lib/policy-store";
import type { ManagedPolicy } from "../types";

/**
 * The policy that locks one of these engine settings, or null. A path is the engine's own name
 * of the setting, for example `promptSuggestionsEnabled`.
 */
export function useManagedPolicy(...paths: string[]): ManagedPolicy | null {
  const policy = useSyncExternalStore(watchPolicy, currentPolicy, () => null);
  const key = paths.join(" ");
  return useMemo(() => {
    if (!policy || !key.split(" ").some((path) => isLocked(policy.lockedSettings, path))) return null;
    // The help page is free text in the policy file; only a real web or mail address becomes a link.
    const supportUrl = /^(https?:\/\/|mailto:)/i.test(policy.supportUrl ?? "") ? policy.supportUrl : undefined;
    return { organization: policy.organization, supportUrl };
  }, [policy, key]);
}
