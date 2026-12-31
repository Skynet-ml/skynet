"use client";

import { useMemo } from "react";

import type { ChatMode } from "@/shared/lib/chat-mode";
import { allowedModes, cliPolicy, lockedMode, type CliPolicy } from "../lib/limits";
import { shownPolicy } from "../lib/policy-store";
import type { ManagedPolicy } from "../types";
import { usePolicySummary } from "./use-managed-policy";

/**
 * The permission modes that the organization allows for a new chat, or for one that `started`, and its
 * name when it does not allow all of them. `locked`: the organization chose the mode of new chats.
 */
export function useAllowedModes(started = false): {
  allowed: readonly ChatMode[];
  policy: ManagedPolicy | null;
  locked: boolean;
} {
  const summary = usePolicySummary();
  return useMemo(() => {
    const allowed = allowedModes(summary, started);
    return {
      allowed,
      policy: summary && allowed.length < 4 ? shownPolicy(summary) : null,
      locked: lockedMode(summary) !== null,
    };
  }, [summary, started]);
}

/** What the organization allows for one CLI, by Skynet's id of it. */
export function useCliPolicy(provider: string): CliPolicy {
  const summary = usePolicySummary();
  return useMemo(() => cliPolicy(summary, provider), [summary, provider]);
}
