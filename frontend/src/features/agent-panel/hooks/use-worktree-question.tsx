"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { EngineError } from "@/features/local-engine";
import {
  engineWorktree,
  isKnownEngineChat,
  removeEngineWorktree,
  type EngineWorktree,
} from "@/features/local-engine/chats";
import {
  ApiError,
  conversationWorktree,
  deleteConversationWorktree,
  type ConversationWorktree,
} from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { pairedMay } from "@/shared/lib/paired-may";

import { isHostedConversation } from "../lib/conversation-api";

/** The chat's worktree. `engine` is set when the local engine holds the chat, so the engine removes it. */
type ChatWorktree = ConversationWorktree & { engine?: EngineWorktree };

async function readWorktree(id: string): Promise<ChatWorktree | null> {
  // Without the right to delete a worktree, the chat goes and its worktree stays.
  if (!isLocalMode() || isHostedConversation(id) || !pairedMay("POST /local/engine/v1/worktrees/remove")) return null;
  const saved = await conversationWorktree(id).catch(() => null);
  if (!isKnownEngineChat(id)) return saved;
  const engine = await engineWorktree(id).catch(() => null);
  if (!engine) return null;
  return {
    worktree_path: engine.path,
    branch: engine.branch,
    // The engine does not know the older chats that only the server has.
    only_chat: engine.onlyChat && saved?.only_chat !== false,
    dirty: engine.dirty,
    engine,
  };
}

const isDirtyError = (error: unknown) =>
  (error instanceof ApiError && error.code === "agent.worktree.dirty") ||
  (error instanceof EngineError && error.reason === "dirty");

interface Asked {
  path: string;
  dirty: boolean;
  answer: (yes: boolean) => void;
}

/**
 * Delete a chat, and ask first if its worktree goes too.
 *
 * The question shows only for a worktree that no other chat uses. "Keep worktree" still deletes
 * the chat. Uncommitted changes go only after a question that names them.
 *
 * Returns:
 *   `removeChat`, which resolves to whether the chat is gone, and the `question` to render.
 */
export function useWorktreeQuestion(): {
  removeChat: (id: string, remove: (id: string) => Promise<boolean>) => Promise<boolean>;
  question: React.ReactNode;
} {
  // Stays after the dialog closes, so its text does not change while it fades out.
  const [asked, setAsked] = React.useState<Asked | null>(null);
  const [open, setOpen] = React.useState(false);
  // Two deletes can run at once, and each question waits for the one before it.
  const lastRef = React.useRef<Promise<unknown>>(Promise.resolve());
  const ask = React.useCallback((path: string, dirty: boolean): Promise<boolean> => {
    const next = lastRef.current.then(
      () =>
        new Promise<boolean>((answer) => {
          setAsked({ path, dirty, answer });
          setOpen(true);
        }),
    );
    lastRef.current = next;
    return next;
  }, []);

  const removeWorktree = React.useCallback(
    async (id: string, { worktree_path: path, dirty, engine }: ChatWorktree) => {
      const drop = (force: boolean): Promise<unknown> =>
        engine ? removeEngineWorktree(engine, force) : deleteConversationWorktree(id, force);
      try {
        try {
          await drop(dirty);
        } catch (error) {
          // The worktree got changes after the question, so the user must hear of them.
          if (!isDirtyError(error)) throw error;
          if (await ask(path, true)) await drop(true);
        }
      } catch (error) {
        toast.error(
          formatMsg("agent.worktree.delete.failed", {
            path: `\u2066${path}\u2069`,
            message: error instanceof Error ? error.message : "",
          }),
        );
      }
    },
    [ask],
  );

  const removeChat = React.useCallback(
    async (id: string, remove: (id: string) => Promise<boolean>) => {
      // Read before the delete: the server finds the worktree through the chat.
      const worktree = await readWorktree(id);
      const both = worktree?.only_chat ? await ask(worktree.worktree_path, worktree.dirty) : false;
      if (!(await remove(id))) return false;
      if (worktree && both) await removeWorktree(id, worktree);
      return true;
    },
    [ask, removeWorktree],
  );

  const answer = (yes: boolean) => {
    setOpen(false);
    asked?.answer(yes);
  };
  const question = (
    <ConfirmDialog
      open={open}
      onOpenChange={(next) => !next && answer(false)}
      variant="danger"
      title={msg("agent.worktree.delete.title")}
      description={msg("agent.worktree.delete.only_chat")}
      confirmLabel={msg("agent.worktree.delete.confirm")}
      cancelLabel={msg("agent.worktree.delete.keep")}
      onConfirm={() => answer(true)}
    >
      <bdi dir="ltr" className="block break-all text-start font-mono text-xs">
        {asked?.path}
      </bdi>
      {asked?.dirty && (
        <p className="text-sm text-destructive">{msg("agent.worktree.delete.dirty")}</p>
      )}
    </ConfirmDialog>
  );
  return { removeChat, question };
}
