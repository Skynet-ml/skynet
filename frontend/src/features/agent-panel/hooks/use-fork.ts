"use client";

// /fork and each message's "Fork from here" button. The server saves the
// fork with copies of its turns, so it is in the history like any chat.

import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import type { MediaAttachment } from "@/shared/ui/agent/media-attachments";
import type { ModelTag } from "@/shared/ui/agent/types";

import { forkConversation, loadConversation } from "../lib/conversation-api";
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
  /** The composer text now; a fork fills the composer only when it is empty. */
  draft: string;
  setDraft: React.Dispatch<React.SetStateAction<string>>;
  /** Puts the forked message's media into the composer when it has none. */
  restoreMedia: (media: readonly MediaAttachment[]) => void;
  /** Puts the forked message's tagged models into the composer. */
  restoreModelTags: (tags: readonly ModelTag[]) => void;
}

/** Fork the chat on view at a message index; `forking` is true while the calls run. */
export function useFork({
  agent,
  store,
  liveChatRef,
  draft,
  setDraft,
  restoreMedia,
  restoreModelTags,
}: UseForkArgs) {
  const forkingRef = React.useRef(false);
  // A fork ends after its calls, so it reads the text typed in the meantime.
  const draftRef = React.useRef(draft);
  React.useEffect(() => {
    draftRef.current = draft;
  });
  // Typed text stays, and then the message's media stays out with its text.
  const fillComposer = React.useCallback(
    (slice: Omit<ForkSlice, "history">) => {
      if (draftRef.current.trim()) return;
      setDraft(slice.draft);
      restoreMedia(slice.media);
      restoreModelTags(slice.modelTags);
    },
    [setDraft, restoreMedia, restoreModelTags],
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
        fillComposer(slice);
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
        });
        store.setActiveId(forked.id);
        store.markSeen(forked.id);
        fillComposer(slice);
      } finally {
        forkingRef.current = false;
        setForking(false);
      }
    },
    [agent, store, liveChatRef, fillComposer],
  );
  return { forking, handleFork };
}
