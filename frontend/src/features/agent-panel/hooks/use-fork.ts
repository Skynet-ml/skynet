"use client";

// /fork, /clone and each reply's "Fork from this response" button. The server saves the
// fork with copies of its turns, so it is in the history like any chat.

import * as React from "react";
import { toast } from "react-toastify";

import { useForkPlace } from "@/features/local-engine/fork-place";
import { msg } from "@/shared/lib/messages";

import { forkConversation, loadConversation, type ConversationDetail } from "../lib/conversation-api";
import { forkOpening, forkSlice } from "../lib/fork";
import type { ConversationStoreState } from "./use-conversation-store";
import type { GeneralistAgentState } from "./use-generalist-agent";

interface UseForkArgs {
  agent: Pick<GeneralistAgentState, "conversationId" | "messages" | "openConversation">;
  store: Pick<ConversationStoreState, "setActiveId" | "upsertFromMeta" | "markSeen">;
  /** The chat on view now; a fork that ends after a switch or a send reads it. */
  liveChatRef: React.RefObject<{ id: string | null; messages: unknown[]; busy: boolean }>;
  /** Gets the fork's saved chat before it opens, also when the panel stays on its source. */
  onLoaded: (conversationId: string, detail: ConversationDetail) => void;
}

/** Fork the chat on view after the reply at an index; `forking` is true while the calls run. */
export function useFork({ agent, store, liveChatRef, onLoaded }: UseForkArgs) {
  const forkingRef = React.useRef(false);
  const [forking, setForking] = React.useState(false);
  const { askForkPlace, forkPlaceQuestion } = useForkPlace();
  const handleFork = React.useCallback(
    async (index: number) => {
      // One fork at a time: a second click during the calls would save a second fork.
      if (forkingRef.current) return;
      const sourceId = agent.conversationId;
      const history = forkSlice(agent.messages, index);
      if (!history || !sourceId) return;
      forkingRef.current = true;
      setForking(true);
      try {
        const sent = liveChatRef.current.messages.length;
        const userTurns = history.filter((m) => m.role === "user").length;
        const forked = await forkConversation(sourceId, userTurns, askForkPlace);
        if (forked === undefined) return;
        if (!forked) {
          toast.error(msg("agent.fork.response_failed"));
          return;
        }
        const load = await loadConversation(forked.id);
        if (load.detail) onLoaded(forked.id, load.detail);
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
        if (!saved?.length && history.some((m) => m.media?.length || m.scheduled)) {
          toast.info(msg("agent.fork.in_history"));
          return;
        }
        agent.openConversation(forked.id, forkOpening(history, saved), {
          savedAt: load.detail?.updatedAt,
          keyPick: load.detail?.keyPick,
        });
        store.setActiveId(forked.id);
        store.markSeen(forked.id);
      } finally {
        forkingRef.current = false;
        setForking(false);
      }
    },
    [agent, store, liveChatRef, onLoaded, askForkPlace],
  );
  return { forking, handleFork, forkPlaceQuestion };
}
