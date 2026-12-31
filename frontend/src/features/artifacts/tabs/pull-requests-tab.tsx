"use client";

import * as React from "react";

import { knownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import { EngineLinkedPulls } from "@/features/local-engine/files";
import { msg } from "@/shared/lib/messages";
import { GitPullRequest } from "@/shared/ui/icons";

import { openPaneTab, type TabProps, type TabView } from "./registry";

/** Whether the chat links to more than `more` pull requests. */
export function useHasPulls(chatId: string | null | undefined, more = 0): boolean {
  return React.useSyncExternalStore(
    onEngineChats,
    () => {
      const pull = chatId ? knownEngineChat(chatId)?.pull : null;
      return !!pull && Math.max(1 + pull.others, pull.layers ?? 1) > more;
    },
    () => false,
  );
}

function PullRequestsLabel() {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <GitPullRequest aria-hidden className="size-3.5 shrink-0" />
      <span className="truncate">{msg("pull_requests.title")}</span>
    </span>
  );
}

function PullRequestsBody({ ctx }: TabProps) {
  if (!ctx.chatKey) return null;
  return (
    <div className="min-h-0 flex-1 overflow-y-auto py-2">
      <EngineLinkedPulls
        key={ctx.chatKey}
        full
        chatId={ctx.chatKey}
        onOpen={(url) => openPaneTab({ kind: "pull-request", ref: url, preview: false })}
      />
    </div>
  );
}

/** All the pull requests that the chat links to. */
export const pullRequestsTab: TabView = {
  name: () => msg("pull_requests.title"),
  Label: PullRequestsLabel,
  Body: PullRequestsBody,
};
