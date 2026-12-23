"use client";

import * as React from "react";

import { DRAFTS_CLEARED_EVENT, draftStorage } from "@/shared/lib/composer-draft-storage";
import type { ModelTag } from "@/shared/ui/agent/types";

import {
  DRAFT_DELETED_EVENT,
  NEW_CHAT_SLOT,
  chatSlot,
  clearOtherOwners,
  dropSlot,
  followView,
  openSlot,
  patchDraft,
  saveDrafts,
  startDrafts,
  type DraftView,
  type DraftsState,
} from "../lib/composer-drafts";

type SetText = React.Dispatch<React.SetStateAction<string>>;
type SetTags = React.Dispatch<React.SetStateAction<readonly ModelTag[]>>;

export interface ComposerDrafts {
  /** The id of the draft on screen. It stays when a new chat becomes a saved one. */
  draftId: string;
  draft: string;
  /** Sets the text of the draft that was on screen when the caller got this setter. */
  setDraft: SetText;
  modelTags: readonly ModelTag[];
  setModelTags: SetTags;
  /** `setDraft` for one draft, for work that ends after a chat change. */
  setDraftOf: (draftId: string, next: React.SetStateAction<string>) => void;
  /** False once the draft's chat is deleted. */
  hasDraft: (draftId: string) => boolean;
  /**
   * Fill the draft of a chat that is not on screen yet; null is the new chat.
   * Returns the draft's id, or null when the user's own text stays.
   */
  fillChat: (
    conversationId: string | null,
    draft: { text: string; modelTags: readonly ModelTag[] },
  ) => string | null;
}

const resolve = <T>(next: React.SetStateAction<T>, prev: T): T =>
  typeof next === "function" ? (next as (prev: T) => T)(prev) : next;

/** The composer's text and model tags, one draft for each chat, kept over a reload. */
export function useComposerDrafts(
  view: DraftView,
  onDrop?: (draftId: string) => void,
): ComposerDrafts {
  const [stored, setStored] = React.useState(() => startDrafts(view, draftStorage()));
  // During render, so the other chat's draft never shows for a frame.
  const state = followView(stored, view, draftStorage());
  if (state !== stored) setStored(state);

  // Handlers read the latest state between renders.
  const latestRef = React.useRef(state);
  React.useLayoutEffect(() => {
    latestRef.current = state;
  }, [state]);
  const commit = React.useCallback((change: (state: DraftsState) => DraftsState) => {
    latestRef.current = change(latestRef.current);
    setStored(change);
  }, []);

  const savedRef = React.useRef<DraftsState | null>(null);
  React.useEffect(() => {
    // A signed-out panel writes nothing: the sign-out cleared the storage.
    if (view.owner === null) return;
    saveDrafts(savedRef.current, state, draftStorage());
    savedRef.current = state;
  }, [state, view.owner]);
  React.useEffect(() => {
    if (view.owner) clearOtherOwners(view.owner);
  }, [view.owner]);

  const onDropRef = React.useRef(onDrop);
  const viewRef = React.useRef(view);
  React.useEffect(() => {
    onDropRef.current = onDrop;
    viewRef.current = view;
  });
  React.useEffect(() => {
    const onDeleted = (e: Event) => {
      const slot = chatSlot((e as CustomEvent<string>).detail);
      const id = latestRef.current.slots[slot];
      if (!id) return;
      commit((s) => dropSlot(s, slot));
      onDropRef.current?.(id);
    };
    const onCleared = () => {
      const ids = Object.keys(latestRef.current.drafts);
      commit((s) => startDrafts(viewRef.current, null, s.next));
      for (const id of ids) onDropRef.current?.(id);
    };
    window.addEventListener(DRAFT_DELETED_EVENT, onDeleted);
    window.addEventListener(DRAFTS_CLEARED_EVENT, onCleared);
    return () => {
      window.removeEventListener(DRAFT_DELETED_EVENT, onDeleted);
      window.removeEventListener(DRAFTS_CLEARED_EVENT, onCleared);
    };
  }, [commit]);

  const setDraftOf = React.useCallback(
    (id: string, next: React.SetStateAction<string>) =>
      commit((s) => patchDraft(s, id, (d) => ({ text: resolve(next, d.text) }))),
    [commit],
  );
  const hasDraft = React.useCallback((id: string) => id in latestRef.current.drafts, []);
  const fillChat = React.useCallback<ComposerDrafts["fillChat"]>(
    (conversationId, draft) => {
      const slot = conversationId ? chatSlot(conversationId) : NEW_CHAT_SLOT;
      commit((s) => openSlot(s, slot, draftStorage()));
      const id = latestRef.current.slots[slot]!;
      if (latestRef.current.drafts[id]!.text.trim()) return null;
      commit((s) => patchDraft(s, id, () => draft));
      return id;
    },
    [commit],
  );

  const draftId = state.shown;
  const setDraft = React.useCallback<SetText>(
    (next) => setDraftOf(draftId, next),
    [draftId, setDraftOf],
  );
  const setModelTags = React.useCallback<SetTags>(
    (next) =>
      commit((s) => patchDraft(s, draftId, (d) => ({ modelTags: resolve(next, d.modelTags) }))),
    [draftId, commit],
  );
  const { text: draft, modelTags } = state.drafts[draftId]!;
  return { draftId, draft, setDraft, modelTags, setModelTags, setDraftOf, hasDraft, fillChat };
}
