"use client";

import * as React from "react";
import { X } from "@/shared/ui/icons";
import { RemovableRow, RowPresence } from "@/shared/ui/list-motion";
import { msg } from "@/shared/lib/messages";

import type { ChatWorkspace } from "../lib/chat-workspace";

const DISMISSED_KEY = "app.cloud-cost-dismissed";
// Enough that a chat in use keeps its answer, with no list that grows forever.
const DISMISSED_MAX = 200;

/** Read the chats whose notice the user dismissed. */
function dismissedChats(): string[] {
  try {
    const stored: unknown = JSON.parse(window.localStorage.getItem(DISMISSED_KEY) ?? "[]");
    return Array.isArray(stored) ? stored.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

/**
 * Say above the composer that a web chat's commands cost sandbox time. The agent can also
 * select the repository, and then nobody opens the picker that has the same text.
 *
 * Args:
 *   chatId: The chat, or null for a new one. The caller also keys the notice with it.
 *   workspace: The chat's repository or folder.
 */
export function CloudCostNotice({ chatId, workspace }: { chatId: string | null; workspace: ChatWorkspace | null }) {
  const [dismissed, setDismissed] = React.useState(() => chatId !== null && dismissedChats().includes(chatId));
  const dismiss = (id: string) => {
    setDismissed(true);
    try {
      const chats = [...dismissedChats().filter((other) => other !== id), id].slice(-DISMISSED_MAX);
      window.localStorage.setItem(DISMISSED_KEY, JSON.stringify(chats));
    } catch {
      // With no storage, the notice comes back after a reload.
    }
  };
  return (
    <RowPresence>
      {workspace?.provider === "github" && !dismissed && (
        <RemovableRow
          as="div"
          role="status"
          className="flex items-start gap-2 px-4 py-1 text-xs text-muted-foreground"
        >
          <p className="min-w-0 flex-1">{msg("agent.workspace.cloud_cost")}</p>
          {/* A new chat has no id to remember the answer with. */}
          {chatId !== null && (
            <button
              type="button"
              aria-label={msg("shared.dismiss")}
              onClick={() => dismiss(chatId)}
              className="shrink-0 rounded p-0.5 hover:text-foreground"
            >
              <X className="size-3.5" aria-hidden="true" />
            </button>
          )}
        </RemovableRow>
      )}
    </RowPresence>
  );
}
