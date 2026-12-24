"use client";

import * as React from "react";

import { lineCommentId, type LineComment } from "./line-comments";
import type { MediaAttachment } from "./media-attachments";
import { movedParts, NO_PARTS, partsIn, type ModelParts } from "./model-parts";
import { moveTags, placedTags, tagRecords } from "./model-tags";
import { joinPastes, splitPastes } from "./pasted-text";
import { sentDraft } from "./sent-draft";
import type { AgentMessage, ModelTag } from "./types";

interface Draft {
  text: string;
  tags: readonly ModelTag[];
  /** The places in `text` that the user did not write. */
  parts: ModelParts;
  /** The sent text that an ended rewind left at the start of `text`. */
  left?: string;
}

interface Rewound {
  index: number;
  /** With `count` and `chatKey`: the chat the rewind belongs to. */
  message: string;
  count: number;
  chatKey: string | number;
  /** The composer before the rewind, for Undo. */
  prior: Draft;
  /** The text the rewind put in the composer. */
  filled: string;
  /** The sent message's own part of `filled`. */
  lead: string;
  media: readonly string[];
  /** The comments the rewind put in the composer. */
  comments: readonly LineComment[];
}

/** A line comment that an ended rewind left in the composer, as the message has it. */
interface LeftComment {
  comment: LineComment;
  /** The message's place in the chat and its content. A chat key changes on each visit. */
  index: number;
  message: string;
}

interface RewindHost {
  messages: readonly AgentMessage[];
  /** Which chat `messages` belong to. */
  chatKey: string | number;
  /** A turn runs or waits. */
  busy: boolean;
  /** Which draft the composer shows, when each chat has its own. The calls below act on that draft. */
  draftKey?: string;
  draft: string;
  modelTags: readonly ModelTag[];
  modelParts?: ModelParts;
  changeDraft: (text: string, tags?: readonly ModelTag[], parts?: ModelParts) => void;
  media?: {
    adopt: (media: readonly MediaAttachment[]) => void;
    release: (ids: readonly string[]) => void;
  };
  comments?: {
    /** The comments in the composer now. */
    list: readonly LineComment[];
    add: (comment: LineComment) => void;
    remove: (comment: LineComment) => void;
  };
}

/** The words of a draft, without its cards. */
const wordsOf = (draft: string) => splitPastes(draft).text.trim();

/** The sent message first, then what was in the composer, as the Claude app does. */
function mergeDrafts(sent: Draft, prior: Draft): Draft {
  const first = wordsOf(sent.text);
  // An undone rewind leaves its text in a composer that the user changed. Text that only
  // starts with the same letters is the user's own.
  const repeats = first !== "" && prior.left === first && wordsOf(prior.text).startsWith(first);
  const merge = (a: string, b: string) => {
    const [top, rest] = [splitPastes(a), splitPastes(b)];
    return joinPastes({
      text: repeats ? rest.text : [top.text, rest.text].filter((t) => t.trim()).join("\n\n"),
      pastes: [...top.pastes, ...rest.pastes.filter((p) => !top.pastes.includes(p))],
      files: [
        ...top.files,
        ...rest.files.filter((f) => !f.id || !top.files.some((t) => t.id === f.id)),
      ],
    });
  };
  const text = merge(sent.text, prior.text);
  const tags = [
    ...(repeats ? [] : moveTags(sent.text, sent.tags, (moved) => merge(moved, prior.text))),
    ...moveTags(prior.text, prior.tags, (moved) => merge(sent.text, moved)),
  ];
  const parts = [
    ...(repeats ? [] : movedParts(sent.text, sent.parts, (moved) => merge(moved, prior.text))),
    ...movedParts(prior.text, prior.parts, (moved) => merge(sent.text, moved)),
  ];
  return { text, tags: tagRecords(placedTags(text, tags)), parts: partsIn(text, parts) };
}

/**
 * Rewind a chat to a sent message: the message goes back in the composer, and it and the turns
 * after it hide.
 *
 * The rewind only hides the turns; the next send replaces them. So a reload, another chat, a turn
 * that starts or Undo shows them again, and nothing is lost before the user sends.
 */
export function useRewind(host: RewindHost) {
  const { messages, chatKey, busy, draft, modelTags, changeDraft, media, comments } = host;
  const { draftKey = "", modelParts = NO_PARTS } = host;
  const [state, setState] = React.useState<Rewound | null>(null);
  const [focusKey, setFocusKey] = React.useState(0);
  // By draft, as each one can hold a rewind's text.
  const left = React.useRef(new Map<string, string | undefined>());
  const leftComments = React.useRef<readonly LeftComment[]>([]);
  const active =
    state &&
    !busy &&
    state.chatKey === chatKey &&
    messages.length === state.count &&
    messages[state.index]?.content === state.message
      ? state
      : null;

  /** The composer's own copy: a changed or moved comment is a new object with the same id. */
  const inComposer = (comment: LineComment, of = host) =>
    of.comments?.list.find((c) => lineCommentId(c) === lineCommentId(comment));

  const leaveComments = (
    { index, message }: Pick<Rewound, "index" | "message">,
    list: readonly LineComment[],
  ) => {
    leftComments.current = [
      ...leftComments.current,
      ...list.map((comment) => ({ comment, index, message })),
    ];
  };

  /** Keep the rewind's message in the composer, and remember which part of it is the message's. */
  const leave = (rewound: Rewound, of = host) => {
    left.current.set(of.draftKey ?? "", rewound.lead);
    leaveComments(rewound, rewound.comments);
  };

  /** Take the rewind's message out of the composer, but only when the user did not change it. */
  const takeBack = (rewound: Rewound, of = host): Draft | null => {
    if (of.draft !== rewound.filled) {
      leave(rewound, of);
      return null;
    }
    left.current.set(of.draftKey ?? "", rewound.prior.left);
    of.media?.release(rewound.media);
    for (const comment of rewound.comments) {
      const now = inComposer(comment, of);
      if (now?.text === comment.text) of.comments?.remove(now);
      // The user changed it, so it stays.
      else if (now) leaveComments(rewound, [comment]);
    }
    return rewound.prior;
  };

  const undo = () => {
    if (!state) return;
    const prior = takeBack(state);
    if (prior) changeDraft(prior.text, prior.tags, prior.parts);
    setState(null);
    setFocusKey((key) => key + 1);
  };

  const rewind = (index: number) => {
    const message = messages[index];
    if (!message || busy) return;
    const prior = (active && takeBack(active)) ?? {
      text: draft,
      tags: modelTags,
      parts: modelParts,
      left: left.current.get(draftKey),
    };
    const sent = sentDraft(message);
    const next = mergeDrafts({ text: sent.draft, tags: sent.tags, parts: sent.parts }, prior);
    changeDraft(next.text, next.tags, next.parts);
    media?.adopt(sent.media);
    // Each left comment stands for one sent comment. One that the user changed stands only for
    // its own message's comment.
    const used = new Set<string>();
    const added = sent.comments.filter((c) => {
      const same = leftComments.current.filter(
        (l) =>
          !used.has(lineCommentId(l.comment)) &&
          inComposer(l.comment) &&
          l.comment.path === c.path &&
          l.comment.line === c.line &&
          l.comment.text === c.text,
      );
      const own = same.find((l) => l.index === index && l.message === message.content);
      const stands = own ?? same.find((l) => inComposer(l.comment)?.text === c.text);
      if (!stands) return true;
      used.add(lineCommentId(stands.comment));
      if (!own) leaveComments({ index, message: message.content }, [stands.comment]);
      return false;
    });
    for (const comment of added) comments?.add(comment);
    setState({
      index,
      message: message.content,
      count: messages.length,
      chatKey,
      prior,
      filled: next.text,
      lead: wordsOf(sent.draft),
      media: sent.media.map((m) => m.id),
      comments: added,
    });
    setFocusKey((key) => key + 1);
  };

  const finish = React.useCallback(() => setState(null), []);

  // The chat changed under the rewind. The message does not stay in the composer of a chat that the
  // user left. Its draft can be off screen now, so the calls of the last commit undo it.
  const lastHost = React.useRef(host);
  const dropped = React.useEffectEvent((rewound: Rewound) => {
    if (rewound.chatKey === chatKey) leave(rewound);
    else {
      const of = lastHost.current;
      const prior = takeBack(rewound, of);
      if (prior) of.changeDraft(prior.text, prior.tags, prior.parts);
    }
    setState(null);
  });
  // Once the user deletes the left text, the same letters typed again are their own.
  React.useEffect(() => {
    const text = left.current.get(draftKey);
    if (text !== undefined && !wordsOf(draft).startsWith(text)) left.current.delete(draftKey);
  }, [draft, draftKey]);
  const stale = state !== null && active === null;
  React.useEffect(() => {
    if (stale && state) dropped(state);
  }, [stale, state]);
  // After the effect above, which reads the host of the commit before.
  React.useEffect(() => {
    lastHost.current = host;
  });

  return { index: active ? active.index : null, rewind, undo, finish, focusKey };
}
