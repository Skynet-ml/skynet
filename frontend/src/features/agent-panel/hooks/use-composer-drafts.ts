"use client";

import * as React from "react";

import { DRAFTS_CLEARED_EVENT, draftStorage } from "@/shared/lib/composer-draft-storage";
import type { PastedSecret } from "@/shared/lib/pasted-secrets";
import type { Message, ModelParts } from "@/shared/ui/agent/model-parts";
import type { KeptDocument } from "@/shared/ui/agent/rich-markdown/editor";
import type { ModelTag } from "@/shared/ui/agent/types";

import {
  DRAFT_DELETED_EVENT,
  NEW_CHAT_SLOT,
  SETUP_SLOT,
  adoptChat as adoptDraft,
  chatSlot,
  clearOtherOwners,
  dropSlot,
  followView,
  giveNewDraft,
  isEmptyDraft,
  joinDrafts,
  openSlot,
  patchDraft,
  restartSetup as restartSetupDraft,
  saveDrafts,
  startDrafts,
  withText,
  type ComposerDraft,
  type DraftView,
  type DraftsState,
} from "../lib/composer-drafts";

/** A new text, or a change of the latest one. A `Message` brings the places in it that the user did not write. */
type NextText = Message | ((prev: string) => Message);
type SetText = (next: NextText) => void;

/** The Mac app's drafts belong to its one user, not to an account. */
export const LOCAL_OWNER = "local";

export interface ComposerDrafts {
  /** The id of the draft on screen. It stays when a new chat becomes a saved one. */
  draftId: string;
  draft: string;
  /** The editor state of each draft that was on screen in this page session, by draft id. */
  editorDocs: Map<string | number, KeptDocument>;
  /** The pasted keys of each draft that wait for the user. In memory only, so no key is saved with a draft. */
  pastedSecrets: Map<string | number, PastedSecret[]>;
  /**
   * Sets the text of the draft that was on screen when the caller got this setter.
   * The tags stay when the new text only adds to the typed text.
   */
  setDraft: SetText;
  modelTags: readonly ModelTag[];
  /** The places in the draft that the user did not write. */
  modelParts: ModelParts;
  /**
   * The user's own edit of that draft: its text, the models that it tags, and the places in it that
   * the user did not write.
   */
  changeDraft: (
    text: string,
    modelTags?: readonly ModelTag[],
    modelParts?: ModelParts,
  ) => void;
  /** `setDraft` for one draft, for work that ends after a chat change. */
  setDraftOf: (draftId: string, next: NextText) => void;
  /** Changes one whole draft, with its tags, for work that ends after a chat change. */
  patchDraftOf: (draftId: string, change: (draft: ComposerDraft) => ComposerDraft) => void;
  /** False once the draft's chat is deleted. */
  hasDraft: (draftId: string) => boolean;
  /** Work that will add to a draft began, so the draft is not empty. Returns the call that ends it. */
  holdDraft: (draftId: string) => () => void;
  /** Put text of the user in the draft of a chat; null is the new chat. Text that is there stays after it. */
  addToChat: (conversationId: string | null, added: ComposerDraft) => void;
  /**
   * A saved chat starts to load over the chat on screen. Returns the call for the end of the load:
   * it gives that chat what the user put in the empty composer of a new chat since then, files too.
   * A chat that has a draft keeps its own, and the new chat keeps this one.
   */
  catchDraft: () => (conversationId: string) => void;
  /** The server gave the chat of this session its id. The chat can be off screen. */
  adoptChat: (sessionKey: string, conversationId: string) => void;
  /** A setup with no server id ended: the next setup does not show its draft. */
  dropSetup: () => void;
  /** The setup chat on screen starts again with no server id and keeps its draft. */
  restartSetup: () => void;
}

const resolve = (next: NextText, prev: string): Message =>
  typeof next === "function" ? next(prev) : next;

/**
 * The composer's text and model tags, one draft for each chat, kept over a reload.
 * `holdsMore` tells if a draft has files or comments, which other hooks keep.
 */
export function useComposerDrafts(
  view: DraftView,
  onDrop?: (draftId: string) => void,
  holdsMore?: (draftId: string) => boolean,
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
  // The account that signs out keeps its session until the sign-out ends.
  const signedOutRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (view.owner !== signedOutRef.current) signedOutRef.current = null;
    // A signed-out panel writes nothing: the sign-out cleared the storage.
    if (view.owner === null || signedOutRef.current !== null) return;
    saveDrafts(savedRef.current, state, draftStorage());
    savedRef.current = state;
  }, [state, view.owner]);
  React.useEffect(() => {
    if (view.owner) clearOtherOwners(view.owner);
  }, [view.owner]);

  const [editorDocs] = React.useState(() => new Map<string | number, KeptDocument>());
  const [pastedSecrets] = React.useState(() => new Map<string | number, PastedSecret[]>());
  const viewRef = React.useRef(view);
  const draftsRef = React.useRef(state.drafts);
  React.useEffect(() => {
    viewRef.current = view;
    const before = draftsRef.current;
    draftsRef.current = state.drafts;
    for (const id of Object.keys(before))
      if (!(id in state.drafts)) {
        editorDocs.delete(id);
        pastedSecrets.delete(id);
        onDrop?.(id);
      }
  });
  React.useEffect(() => {
    const onDeleted = (e: Event) => {
      const slot = chatSlot((e as CustomEvent<string>).detail);
      commit((s) => dropSlot(s, slot));
    };
    const onCleared = () => {
      const { owner } = viewRef.current;
      // The Mac app's one user stays after an unlink, and their next drafts are kept.
      if (owner !== LOCAL_OWNER) signedOutRef.current = owner;
      commit((s) => startDrafts(viewRef.current, null, s.next));
    };
    window.addEventListener(DRAFT_DELETED_EVENT, onDeleted);
    window.addEventListener(DRAFTS_CLEARED_EVENT, onCleared);
    return () => {
      window.removeEventListener(DRAFT_DELETED_EVENT, onDeleted);
      window.removeEventListener(DRAFTS_CLEARED_EVENT, onCleared);
    };
  }, [commit]);

  const setDraftOf = React.useCallback(
    (id: string, next: NextText) =>
      commit((s) => patchDraft(s, id, (d) => withText(d, resolve(next, d.text)))),
    [commit],
  );
  const patchDraftOf = React.useCallback<ComposerDrafts["patchDraftOf"]>(
    (id, change) => commit((s) => patchDraft(s, id, change)),
    [commit],
  );
  const hasDraft = React.useCallback((id: string) => id in latestRef.current.drafts, []);
  const holdsMoreRef = React.useRef(holdsMore);
  React.useLayoutEffect(() => {
    holdsMoreRef.current = holdsMore;
  });
  // One entry for each piece of work under way.
  const workRef = React.useRef(new Set<{ draftId: string }>());
  const holdDraft = React.useCallback((id: string) => {
    const work = { draftId: id };
    workRef.current.add(work);
    return () => void workRef.current.delete(work);
  }, []);
  const isEmpty = React.useCallback(
    (id: string) =>
      isEmptyDraft(latestRef.current.drafts[id]!) &&
      ![...workRef.current].some((work) => work.draftId === id) &&
      !pastedSecrets.has(id) &&
      !holdsMoreRef.current?.(id),
    [pastedSecrets],
  );
  const idOf = React.useCallback(
    (conversationId: string | null) => {
      const slot = conversationId ? chatSlot(conversationId) : NEW_CHAT_SLOT;
      commit((s) => openSlot(s, slot, draftStorage()));
      return latestRef.current.slots[slot]!;
    },
    [commit],
  );
  const addToChat = React.useCallback<ComposerDrafts["addToChat"]>(
    (conversationId, added) => {
      const id = idOf(conversationId);
      commit((s) => patchDraft(s, id, (d) => (isEmptyDraft(d) ? added : joinDrafts(added, d))));
    },
    [commit, idOf],
  );
  const catchDraft = React.useCallback<ComposerDrafts["catchDraft"]>(() => {
    const { slot, shown } = latestRef.current;
    const blank = slot === NEW_CHAT_SLOT && isEmpty(shown);
    return (conversationId) => {
      const now = latestRef.current;
      // Another slot or id: the chat was sent, or another account signed in, since then.
      if (!blank || now.slot !== NEW_CHAT_SLOT || now.shown !== shown || isEmpty(shown)) return;
      if (isEmpty(idOf(conversationId))) commit((s) => giveNewDraft(s, conversationId));
    };
  }, [commit, idOf, isEmpty]);
  const adoptChat = React.useCallback(
    (sessionKey: string, id: string) => commit((s) => adoptDraft(s, sessionKey, id)),
    [commit],
  );
  const dropSetup = React.useCallback(() => commit((s) => dropSlot(s, SETUP_SLOT)), [commit]);
  const restartSetup = React.useCallback(() => commit(restartSetupDraft), [commit]);

  const draftId = state.shown;
  const setDraft = React.useCallback<SetText>(
    (next) => setDraftOf(draftId, next),
    [draftId, setDraftOf],
  );
  const changeDraft = React.useCallback<ComposerDrafts["changeDraft"]>(
    (text, modelTags = [], modelParts = []) =>
      commit((s) => patchDraft(s, draftId, () => ({ text, modelTags, modelParts }))),
    [draftId, commit],
  );
  const { text: draft, modelTags, modelParts } = state.drafts[draftId]!;
  return {
    draftId,
    draft,
    editorDocs,
    pastedSecrets,
    setDraft,
    modelTags,
    modelParts,
    changeDraft,
    setDraftOf,
    patchDraftOf,
    hasDraft,
    holdDraft,
    addToChat,
    catchDraft,
    adoptChat,
    dropSetup,
    restartSetup,
  };
}
