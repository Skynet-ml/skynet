"use client";

import * as React from "react";
import { useUserPrefs } from "@/features/settings";

import { normalizeChatMode } from "@/shared/lib/chat-mode";
import type { ChatMode } from "../lib/types";

/** The chat's permission mode, kept in the user's prefs; a legacy trust mode reads as its new mode. */
export function useChatMode(): { mode: ChatMode; setMode: (m: ChatMode) => void } {
  const { prefs, setPref } = useUserPrefs();
  const mode = normalizeChatMode(prefs.agentTrustMode);
  const setMode = React.useCallback(
    // The control itself shows the new mode, so a "saved" toast is noise.
    (m: ChatMode) => setPref("agentTrustMode", m, { quiet: true }),
    [setPref],
  );
  return { mode, setMode };
}
