"use client";

// /fork and each message's "Fork from here" button. The server saves the
// fork with copies of its turns, so it is in the history like any chat.

import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import type { MediaAttachment } from "@/shared/ui/agent/media-attachments";

import { forkConversation, loadConversation } from "../lib/conversation-api";
import type { ComposerDraft } from "../lib/composer-drafts";
import { forkOpening, forkSlice, type ForkSlice } from "../lib/fork";
import type { ConversationStoreState } from "./use-conversation-store";
import type { GeneralistAgentState } from "./use-generalist-agent";

interface UseForkArgs {
  agent: Pick<
    GeneralistAgentState,
    "conversationId" | "messages" | "newSession" | "openConversation"
  >;
  store: Pick<ConversationStoreState, "setActiveId" | "upsertFromMeta" | "markSeen">;
  /** The chat on view now; a fork that ends after a switch or a send reads it. */
  liveChatRef: React.RefObject<{ id: string | null; messages: unknown[]; busy: boolean }>;
  /**
   * Puts the forked message into the draft of the chat it opens, null for a
   * new chat. Returns the draft's id, or null when that draft is not empty.
   */
  fillChat: (
    conversationId: string | null,
    draft: ComposerDraft,
  ) => string | null;
  /** Puts the forked message's media into a draft that has none. */
  restoreMedia: (media: readonly MediaAttachment[], draftId: string) => void;
}

/** Fork the chat on view at a message index; `forking` is true while the calls run. */
export function useFork({ agent, store, liveChatRef, fillChat, restoreMedia }: UseForkArgs) {
  const forkingRef = React.useRef(false);
  // A draft that is not empty stays, and then the message's media stays out with its text.
  const fillComposer = React.useCallback(
    (conversationId: string | null, slice: Omit<ForkSlice, "history">) => {
      const draftId = fillChat(conversationId, {
        text: slice.draft,
        modelTags: slice.modelTags,
        modelParts: slice.modelParts,
      });
      if (draftId) restoreMedia(slice.media, draftId);
    },
    [fillChat, restoreMedia],
  );
  const [forking, setForking] = React.useState(false);
  const handleFork = React.useCallback(
    async (index: number) => {
      // One fork at a time: a second click during the calls would save a second fork.
      if (forkingRef.current) return;
      const sourceId = agent.conversationId;
      const slice = forkSlice(agent.messages, index);
      if (!slice || !sourceId) return;
      if (!slice.history.length) {
        agent.newSession();
        store.setActiveId(null);
        fillComposer(null, slice);
        return;
      }
      forkingRef.current = true;
      setForking(true);
      try {
        const sent = liveChatRef.current.messages.length;
        const userTurns = slice.history.filter((m) => m.role === "user").length;
        const forked = await forkConversation(sourceId, userTurns);
        if (!forked) {
          toast.error(msg("agent.fork.failed"));
          return;
        }
        const load = await loadConversation(forked.id);
        store.upsertFromMeta(forked.id, forked.title);
        // The user opened another chat or sent a message during the calls: the
        // fork stays in the history, and the panel stays where the user is.
        const live = liveChatRef.current;
        if (live.id !== sourceId || live.busy || live.messages.length !== sent) return;
        const saved = load.detail?.messages;
        // The slice names the source chat's files, not the fork's copies, so a
        // regenerate from it would not replace the stored turn. The fork stays
        // in the history; opening it there loads the right ids. A scheduled run
        // needs its ids too: the server refuses each send that does not name them.
        if (!saved?.length && slice.history.some((m) => m.media?.length || m.scheduled)) {
          toast.info(msg("agent.fork.in_history"));
          return;
        }
        agent.openConversation(forked.id, forkOpening(slice.history, saved), {
          savedAt: load.detail?.updatedAt,
          keyPick: load.detail?.keyPick,
        });
        store.setActiveId(forked.id);
        store.markSeen(forked.id);
        fillComposer(forked.id, slice);
      } finally {
        forkingRef.current = false;
        setForking(false);
      }
    },
    [agent, store, liveChatRef, fillComposer],
  );
  return { forking, handleFork };
}
