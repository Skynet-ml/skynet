"use client";

import * as React from "react";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { parseWorkspace, rawWorkspace, type ChatWorkspace } from "../lib/chat-workspace.ts";

/** The page that owns the chat links. */
export const CHAT_PATH = "/chat";

export interface ChatDeepLinkArgs {
  pathname: string | null;
  searchParams: Pick<URLSearchParams, "get">;
  /** The setup's chat holds only the setup chat, so links wait until it closes. */
  inSetup: boolean;
  onOpen: (id: string) => void;
  /** Open a blank chat; a project's "+" in the sidebar passes that project. */
  onNew: (workspace: ChatWorkspace | null) => void;
  /** Strip the link from the URL. */
  replace: (href: string) => void;
}

/**
 * Handle the /chat page's links: ``?chat=<id>`` opens one chat and ``?new=1``
 * opens a blank one; ``&project=<json>`` binds that blank chat to a project.
 *
 * The panel mounts in the app shell, but the links count only on /chat:
 * other pages can use the same params for their own links.
 * Each param goes from the URL at once, so a refresh or back-nav does not
 * act on it again. Each mark clears once its param is gone, so the same link
 * works again.
 */
export function useChatDeepLinks({
  pathname,
  searchParams,
  inSetup,
  onOpen,
  onNew,
  replace,
}: ChatDeepLinkArgs): void {
  const onChat = pathname === CHAT_PATH;
  const chatId = onChat ? searchParams.get("chat") : null;
  const wantsNew = onChat && searchParams.get("new") === "1";
  const project = wantsNew ? searchParams.get("project") : null;

  const openedRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (!chatId) {
      openedRef.current = null;
      return;
    }
    if (inSetup || openedRef.current === chatId) return;
    openedRef.current = chatId;
    onOpen(chatId);
    replace(CHAT_PATH);
  }, [chatId, inSetup, onOpen, replace]);

  const startedRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (!wantsNew) {
      startedRef.current = null;
      return;
    }
    const link = project ?? "";
    if (inSetup || startedRef.current === link) return;
    startedRef.current = link;
    onNew(project ? parseProject(project) : null);
    replace(CHAT_PATH);
  }, [inSetup, wantsNew, project, onNew, replace]);
}

/**
 * Build the link that opens a blank chat, bound to a project when one is given.
 *
 * Args:
 *   workspace: The project for the new chat, or null for none.
 *
 * Returns:
 *   The /chat link with ``new=1`` and, for a project, its ``project`` param.
 */
export function newChatHref(workspace: ChatWorkspace | null): string {
  const raw = rawWorkspace(workspace);
  if (!raw) return `${CHAT_PATH}?new=1`;
  // The server reads the branch from Git; the new chat's menu shows it before that.
  const project = { ...raw, worktree_branch: workspace?.worktreeBranch };
  return `${CHAT_PATH}?new=1&project=${encodeURIComponent(JSON.stringify(project))}`;
}

/** Read a ``project`` param; anything malformed opens the chat with no project. */
function parseProject(param: string): ChatWorkspace | null {
  try {
    return parseWorkspace(JSON.parse(param));
  } catch {
    return null;
  }
}
