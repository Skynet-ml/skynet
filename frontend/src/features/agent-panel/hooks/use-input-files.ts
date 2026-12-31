"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import type { MediaAttachment } from "@/shared/ui/agent/media-attachments";
import type { AttachedFile } from "@/shared/ui/agent/pasted-text";
import { sortAttachments } from "@/shared/ui/agent/sort-attachments";

import { MAX_MEDIA_PER_MESSAGE } from "../lib/chat-media";
import type { UserInputRequestPayload } from "../lib/types";
import { engineChatOf } from "../lib/engine-turns";
import { idOf } from "../lib/window-files";
import { useChatMedia, type DraftUpload } from "./use-chat-media";
import { isPreparing, useWindowFiles } from "./use-window-files";

// The files of an answer follow T3 Code's question attachments: each question
// keeps its own, files alone answer it, and one that uploads or failed holds the answer.

type Card = AttachedFile & { id: string };

const NO_CARDS: readonly Card[] = [];

/** The files on the answers to one question request; the tiles are of the question on screen. */
export interface InputFiles {
  media: readonly MediaAttachment[];
  cards: readonly Card[];
  originals: readonly MediaAttachment[];
  uploads: DraftUpload[];
  /** The file cards whose upload failed: a card has no mark of its own, as a media tile has. */
  failed: string[];
  /** Why the question on screen must wait for its files. */
  blocked: string | null;
  /** The ids of the questions that have files. */
  attached: ReadonlySet<string>;
  /** Attach files to the question on screen; absent where the server takes none. */
  attach?: (files: File[]) => void;
  removeMedia: (id: string) => void;
  removeCard: (index: number) => void;
}

/**
 * The files that go with the answers to a local CLI's questions.
 *
 * Args:
 *   request: The questions on screen.
 *   step: The question on screen.
 *   open: The server takes files for this request: the chat is on this Mac and its CLI still waits.
 *   elsewhere: The question is of a chat on another computer.
 */
export function useInputFiles(
  request: UserInputRequestPayload | null,
  step: number,
  open: boolean,
  elsewhere = false,
): InputFiles & {
  /** The stored files to send, by question id. */
  attachments: Record<string, string[]>;
  /** The first question that waits for its files, or -1. */
  blockedStep: number;
  /** Delete every file of the request, once its answers went. */
  discard: () => void;
} {
  const questions = request?.questions ?? [];
  const question = questions[Math.min(Math.max(step, 0), questions.length - 1)];
  const draftOf = (id: string) => `${request?.requestId}:${id}`;
  const draft = question ? draftOf(question.id) : "";
  const stored = useChatMedia(draft);
  const [allCards, setAllCards] = React.useState<Record<string, readonly Card[]>>({});
  const cards = allCards[draft] ?? NO_CARDS;
  const inWindow = useWindowFiles();

  const states = questions.map((q) => stored.states(draftOf(q.id), allCards[draftOf(q.id)] ?? NO_CARDS));
  const count = states.flat().length;
  const reasons = states.map((files) =>
    files.some((file) => file.failed)
      ? msg("agent.media.remove_failed")
      : // Undo of a removed file can pass the limit.
        files.length > 0 && count > MAX_MEDIA_PER_MESSAGE
        ? msg("agent.media.too_many", { max: MAX_MEDIA_PER_MESSAGE })
        : files.some((file) => file.id === null)
          ? msg("agent.media.uploading")
          : null,
  );

  const attach = (files: File[]) => {
    const room = Math.max(0, MAX_MEDIA_PER_MESSAGE - count);
    if (files.length > room)
      toast.error(msg("agent.media.too_many", { max: MAX_MEDIA_PER_MESSAGE }));
    const added = sortAttachments(files.slice(0, room), true);
    if (added.media.length) stored.addFiles(added.media);
    if (!added.cards.length) return;
    setAllCards((all) => ({
      ...all,
      [draft]: [...(all[draft] ?? NO_CARDS), ...added.cards.map(({ card }) => card)],
    }));
    stored.addOriginals(added.cards.map(({ file, card }) => ({ file, card: card.id })));
  };

  // The answer to an MCP server's form goes to that server, which takes no files.
  const takesFiles = open && question && !question.confirm && !question.skippable;

  // The engine takes the files with the answer, with T3's limits, so Skynet's own store does not get them.
  // After the turn ends, its files stay on the card, which says that a late answer goes without them.
  const inRequest = (group: string) => group.startsWith(`${request?.requestId}:`);
  const inEngine = () => elsewhere || engineChatOf(request!.requestId) !== null || inWindow.files.some(({ group }) => inRequest(group));
  if (request && inEngine()) {
    const of = (id: string) => inWindow.files.filter((each) => each.group === draftOf(id));
    const shown = question ? of(question.id) : [];
    const shownCards = shown.flatMap((each) => ("card" in each ? [each.card] : []));
    const waits = questions.map((q) => of(q.id).some(isPreparing));
    return {
      media: shown.flatMap((each) => ("media" in each ? [each.media] : [])),
      cards: shownCards,
      originals: shown.flatMap((each) => ("card" in each && each.original ? [each.original] : [])),
      uploads: [],
      failed: [],
      blocked: open && question && shown.some(isPreparing) ? msg("agent.media.image_preparing") : null,
      attached: new Set(questions.filter((q) => of(q.id).length > 0).map((q) => q.id)),
      ...(takesFiles ? { attach: (files: File[]) => inWindow.add(files, draft, inRequest) } : {}),
      removeMedia: inWindow.remove,
      removeCard: (index) => inWindow.remove(shownCards[index]!.id),
      attachments: Object.fromEntries(
        questions.flatMap((q) => {
          const ids = of(q.id).map(idOf);
          return ids.length ? [[q.id, ids]] : [];
        }),
      ),
      blockedStep: open ? waits.indexOf(true) : -1,
      discard: () => inWindow.clear(inRequest),
    };
  }

  return {
    media: stored.tiles,
    cards,
    originals: stored.shownOriginals(cards),
    uploads: stored.uploads(cards),
    failed: stored
      .states("", cards)
      .flatMap((file, i) => (file.failed ? [cards[i]!.name] : [])),
    // A late answer goes as a message without the files, so they hold nothing.
    blocked: open && question ? reasons[questions.indexOf(question)]! : null,
    attached: new Set(questions.filter((_, i) => states[i]!.length > 0).map((q) => q.id)),
    ...(takesFiles ? { attach } : {}),
    removeMedia: stored.remove,
    removeCard: (index) =>
      setAllCards((all) => ({ ...all, [draft]: (all[draft] ?? NO_CARDS).toSpliced(index, 1) })),
    attachments: Object.fromEntries(
      questions.flatMap((q, i) => {
        const ids = states[i]!.flatMap((file) => (file.id && !file.failed ? [file.id] : []));
        return ids.length ? [[q.id, ids]] : [];
      }),
    ),
    blockedStep: open ? reasons.findIndex((reason) => reason !== null) : -1,
    discard: () => {
      const drafts = questions.map((q) => draftOf(q.id));
      for (const id of drafts) stored.discard(id);
      setAllCards((all) =>
        Object.fromEntries(Object.entries(all).filter(([id]) => !drafts.includes(id))),
      );
    },
  };
}
