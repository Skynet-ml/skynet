"use client";

import * as React from "react";
import type { ConversationDetail } from "../lib/conversation-api";
import type { ComposerDrafts } from "./use-composer-drafts";

interface SavedChat {
  detail: ConversationDetail | null;
  /** The server has no such chat. */
  missing: boolean;
  /** The user went on to another chat, so this answer opens nothing and is no failure. */
  dropped?: true;
}

interface ChatLoad {
  id: string;
  answer: Promise<SavedChat>;
  giveDraft: ((id: string) => void) | undefined;
}

const NO_ANSWER: SavedChat = { detail: null, missing: false, dropped: true };
// Send stays off while a chat loads, so a load that never answers must end.
const ANSWER_LIMIT_MS = 30_000;

type ReadChat = (id: string, signal?: AbortSignal, onAnswer?: () => void) => Promise<SavedChat>;

/** Read a chat, and stop the read when the server's answer does not start in time. */
function readWithLimit(read: ReadChat, id: string): Promise<SavedChat> {
  const wait = new AbortController();
  const timer = setTimeout(() => wait.abort(), ANSWER_LIMIT_MS);
  const answered = () => clearTimeout(timer);
  return read(id, wait.signal, answered).finally(answered);
}

/** The first of two answers that has a chat, or `own` when neither has one. */
function firstWithChat(own: Promise<SavedChat>, earlier: Promise<SavedChat>): Promise<SavedChat> {
  const withChat = (answer: Promise<SavedChat>) =>
    answer.then((chat) => (chat.detail ? chat : Promise.reject(chat)));
  return Promise.any([withChat(own), withChat(earlier)]).catch(() => own);
}

/**
 * The saved chat that loads now. The user can go on to another chat, a new chat or the setup
 * while the server answers, so only the newest pick gets its answer; an older one reads as no chat.
 *
 * Args:
 *   inSetup: The setup's chat is on view, so no other chat may take its place.
 *   read: Loads one saved chat from the server; an aborted load reads as no chat.
 *   drafts: The composer's drafts; what the user types during a load goes to the chat that opens.
 */
export function useLoadingChat(
  inSetup: boolean,
  read: ReadChat,
  drafts: React.RefObject<Pick<ComposerDrafts, "catchDraft"> | null>,
) {
  const [loadingChat, setLoadingChat] = React.useState<string | null>(null);
  // The chat of the last load. It stays after the load, so the time of the wait is this chat's.
  const [loadSubject, setLoadSubject] = React.useState<string | null>(null);
  // When that load began: it can begin before the chat is on view.
  const [loadBegan, setLoadBegan] = React.useState<number | null>(null);
  // The last load gave its chat; a load that failed or was dropped did not.
  const [loadOpened, setLoadOpened] = React.useState(false);
  const current = React.useRef<ChatLoad | null>(null);
  const picking = React.useRef(false);
  const show = React.useCallback((load: ChatLoad | null) => {
    current.current = load;
    setLoadingChat(load?.id ?? null);
    if (load) setLoadSubject(load.id);
    setLoadOpened(false);
  }, []);
  const dropLoad = React.useCallback(() => show(null), [show]);

  /** Run `open`, which opens the chat that the user picked. The read that it starts is a pick's load. */
  const asPick = React.useCallback((open: () => void) => {
    picking.current = true;
    try {
      open();
    } finally {
      picking.current = false;
    }
  }, []);

  const loadConversation = React.useCallback(
    async (id: string): Promise<SavedChat> => {
      // The setup and the reload of the chat on view read too, and they have their own checks.
      if (!picking.current) return read(id);
      // A second pick of the chat that loads keeps what the user typed since the first one,
      // and the first request that has the chat opens it.
      const first = current.current?.id === id ? current.current : null;
      const own = readWithLimit(read, id);
      const answer = first ? firstWithChat(own, first.answer) : own;
      const load = {
        id,
        answer,
        giveDraft: first ? first.giveDraft : drafts.current?.catchDraft(),
      };
      show(load);
      if (!first) setLoadBegan(Date.now());
      const chat = await answer;
      if (current.current !== load) return NO_ANSWER;
      dropLoad();
      if (chat.detail) {
        setLoadOpened(true);
        load.giveDraft?.(id);
      }
      return chat;
    },
    [read, drafts, show, dropLoad],
  );
  const getConversation = React.useCallback(
    async (id: string) => (await loadConversation(id)).detail,
    [loadConversation],
  );

  React.useEffect(() => {
    if (inSetup) dropLoad();
  }, [inSetup, dropLoad]);
  return {
    loadingChat,
    loadSubject,
    loadBegan,
    loadOpened,
    asPick,
    loadConversation,
    getConversation,
    dropLoad,
  };
}
