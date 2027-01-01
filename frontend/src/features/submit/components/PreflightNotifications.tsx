"use client";

import { useEffect } from "react";

import { setupDraftApi } from "@/shared/lib/api";
import { isPairedBrowser } from "@/shared/lib/runtime-env";
import { SETUP_SUBMITTED_EVENT } from "@/shared/lib/setup-draft";

import { removeAgentLaunchedDraft } from "../hooks/use-chat-draft";

/**
 * Delete the setup draft of the chat whose run the agent started. A wizard
 * that shows that chat deletes the draft itself.
 *
 * Args:
 *   event: The submit signal; its detail names the account and the chat.
 */
function forgetSubmittedSetup(event: Event) {
  // The draft is in the owner's account.
  if (isPairedBrowser()) return;
  const detail = (event as CustomEvent<{ account?: unknown; conversationId?: unknown }>).detail;
  const account = detail?.account;
  const chat = detail?.conversationId;
  if (typeof account !== "string" || !account || typeof chat !== "string" || !chat) return;
  void removeAgentLaunchedDraft(setupDraftApi, chat, account);
}

/**
 * Deletes, from the root, the setup draft of a chat whose run the agent
 * started on any page. Renders nothing.
 */
export function PreflightNotifications() {
  useEffect(() => {
    window.addEventListener(SETUP_SUBMITTED_EVENT, forgetSubmittedSetup);
    return () => window.removeEventListener(SETUP_SUBMITTED_EVENT, forgetSubmittedSetup);
  }, []);
  return null;
}
