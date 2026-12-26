/**
 * The composer drafts, one for each chat.
 *
 * A draft has an opaque id that async work (an upload, a take, a dataset read)
 * keeps, and a slot that says which chat it belongs to. A new chat that gets
 * its first message, and then its server id, moves its draft to a new slot.
 * The id stays, so work that started before the move still finds the draft.
 */
import type { ModelTag } from "@/shared/ui/agent/types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { DRAFT_KEY_PREFIX, clearStoredDrafts } from "../../../shared/lib/composer-draft-storage.ts";
import type { DraftStorage } from "@/shared/lib/composer-draft-storage";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { NO_PARTS, asWritten, joinWritten, movedParts, partsIn, updatedParts, type Message, type ModelParts } from "../../../shared/ui/agent/model-parts.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { moveTags, placedTags, restoreTags, shiftTags, tagRecords } from "../../../shared/ui/agent/model-tags.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { joinPastes, splitPastes } from "../../../shared/ui/agent/pasted-text.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { parseStoredModelTags } from "./stored-model-tags.ts";

export interface ComposerDraft {
  text: string;
  /** The models that the text tags, with their places in it. */
  modelTags: readonly ModelTag[];
  /** The places in the text that the user did not write. */
  modelParts: ModelParts;
}

export interface DraftView {
  /** Who the drafts belong to; null while the session loads. */
  owner: string | null;
  conversationId: string | null;
  /** The open chat's local key, which a new chat keeps when it gets its id. */
  sessionKey: string;
  /** The chat has no message yet. */
  blank: boolean;
  /** The setup chat is open; its blank draft is not the new chat's draft. */
  setup: boolean;
}

export interface DraftsState {
  owner: string | null;
  sessionKey: string;
  /** The slot on screen, and the id of its draft. */
  slot: string;
  shown: string;
  slots: Readonly<Record<string, string>>;
  drafts: Readonly<Record<string, ComposerDraft>>;
  /** The number of the next draft id. Ids are never used again. */
  next: number;
  /** Changes at a sign-out and for another account, so older work can tell. */
  since: number;
}

/** Tells the open panel that a chat is gone, with the chat's id as detail. */
export const DRAFT_DELETED_EVENT = "composer-draft:deleted";

/** A longer draft stays in memory only, so one chat cannot fill the storage. */
const MAX_STORED_CHARS = 100_000;
const EMPTY: ComposerDraft = { text: "", modelTags: [], modelParts: NO_PARTS };

/**
 * No text. A model tag, a file card and a dataset card are part of the text.
 * `fillChat` also asks for what a draft holds outside this state.
 */
export const isEmptyDraft = ({ text }: Pick<ComposerDraft, "text">): boolean => !text.trim();

export const NEW_CHAT_SLOT = "new";
export const SETUP_SLOT = "setup";
export const chatSlot = (conversationId: string) => `c:${conversationId}`;
const sessionSlot = (sessionKey: string) => `s:${sessionKey}`;
/** Only these slots mean the same chat after a reload. */
const isStoredSlot = (slot: string) => slot === NEW_CHAT_SLOT || slot.startsWith("c:");

function viewSlot(view: DraftView): string {
  if (view.conversationId) return chatSlot(view.conversationId);
  // The setup has one chat, which can come back under another session key.
  if (view.setup) return SETUP_SLOT;
  return view.blank ? NEW_CHAT_SLOT : sessionSlot(view.sessionKey);
}

/** A short hash, so the storage keys do not show the account's email. */
function ownerKey(owner: string): string {
  let a = 0xdeadbeef;
  let b = 0x41c6ce57;
  for (let i = 0; i < owner.length; i++) {
    const code = owner.charCodeAt(i);
    a = Math.imul(a ^ code, 2654435761);
    b = Math.imul(b ^ code, 1597334677);
  }
  return (a >>> 0).toString(36) + (b >>> 0).toString(36);
}

const recordKey = (owner: string, slot: string) => `${DRAFT_KEY_PREFIX}${ownerKey(owner)}:${slot}`;

function readDraft(
  storage: DraftStorage | null,
  owner: string | null,
  slot: string,
): ComposerDraft {
  if (!storage || !owner || !isStoredSlot(slot)) return EMPTY;
  try {
    const saved: unknown = JSON.parse(storage.getItem(recordKey(owner, slot)) ?? "null");
    if (!saved || typeof saved !== "object") return EMPTY;
    const { text, modelTags, modelParts } = saved as Record<keyof ComposerDraft, unknown>;
    const kept = typeof text === "string" ? text : "";
    return {
      text: kept,
      // A tag with no place comes from an older draft: its text is plain text.
      modelTags: (parseStoredModelTags(modelTags) ?? []).filter((tag: ModelTag) => tag.at),
      modelParts: partsIn(kept, modelParts),
    };
  } catch {
    return EMPTY;
  }
}

/**
 * The text that the storage keeps. A file card holds the file's whole text, and its
 * dataset or original does not survive a reload, so the card stays out.
 */
function withoutFiles(text: string): string {
  const parts = splitPastes(text);
  return parts.files.length ? joinPastes({ ...parts, files: [] }) : text;
}

function writeDraft(
  storage: DraftStorage | null,
  owner: string,
  slot: string,
  draft: ComposerDraft,
): void {
  if (!storage || !isStoredSlot(slot)) return;
  const text = withoutFiles(draft.text);
  try {
    // First, so a write that fails leaves no older draft to come back.
    storage.removeItem(recordKey(owner, slot));
    const kept: ComposerDraft = {
      text,
      modelTags: moveTags(draft.text, draft.modelTags, withoutFiles),
      modelParts: movedParts(draft.text, draft.modelParts, withoutFiles),
    };
    if (isEmptyDraft(kept) || text.length > MAX_STORED_CHARS) return;
    storage.setItem(recordKey(owner, slot), JSON.stringify(kept));
  } catch {
    // Full or blocked storage: the draft stays in memory for this page.
  }
}

/** Delete the drafts that another account left in this browser. */
export function clearOtherOwners(owner: string, storage?: DraftStorage | null): void {
  const own = recordKey(owner, "");
  clearStoredDrafts((key) => !key.startsWith(own), storage);
}

/** Delete a deleted chat's draft, from the storage and from the open panel. */
export function forgetChatDraft(conversationId: string): void {
  clearStoredDrafts((key) => key.endsWith(`:${chatSlot(conversationId)}`));
  if (typeof window !== "undefined")
    window.dispatchEvent(new CustomEvent(DRAFT_DELETED_EVENT, { detail: conversationId }));
}

/** Give a slot a draft, from the storage when it has none yet. */
export function openSlot(
  state: DraftsState,
  slot: string,
  storage: DraftStorage | null,
): DraftsState {
  if (state.slots[slot]) return state;
  const id = `draft-${state.next}`;
  return {
    ...state,
    next: state.next + 1,
    slots: { ...state.slots, [slot]: id },
    drafts: { ...state.drafts, [id]: readDraft(storage, state.owner, slot) },
  };
}

function moveSlot(state: DraftsState, from: string, to: string): DraftsState {
  const { [from]: id, ...slots } = state.slots;
  if (!id || from === to) return state;
  const { [slots[to] ?? ""]: _replaced, ...drafts } = state.drafts;
  return { ...state, slots: { ...slots, [to]: id }, drafts };
}

function show(state: DraftsState, slot: string, view: DraftView, storage: DraftStorage | null) {
  const opened = openSlot(state, slot, storage);
  return { ...opened, slot, sessionKey: view.sessionKey, shown: opened.slots[slot]! };
}

export function startDrafts(view: DraftView, storage: DraftStorage | null, next = 0): DraftsState {
  const state = {
    owner: view.owner,
    sessionKey: "",
    slot: "",
    shown: "",
    slots: {},
    drafts: {},
    next,
    since: next,
  };
  return show(state, viewSlot(view), view, storage);
}

/** The state for the chat on screen. The same object when nothing changed. */
export function followView(
  state: DraftsState,
  view: DraftView,
  storage: DraftStorage | null,
): DraftsState {
  // Another account signed in on this page: nothing of the first one stays.
  if (view.owner && state.owner && view.owner !== state.owner)
    return startDrafts(view, storage, state.next);
  let next = state;
  if (view.owner && !state.owner) {
    // The session loaded after the panel. Text and tags from meanwhile stay.
    const drafts = { ...state.drafts };
    for (const [slot, id] of Object.entries(state.slots))
      if (isEmptyDraft(drafts[id]!)) drafts[id] = readDraft(storage, view.owner, slot);
    next = { ...state, owner: view.owner, drafts };
  }
  const slot = viewSlot(view);
  if (slot === state.slot && view.sessionKey === state.sessionKey) return next;
  const sameChat = view.sessionKey === state.sessionKey;
  // The first message makes a real chat of the blank one, so the draft goes with it.
  if (sameChat && state.slot === NEW_CHAT_SLOT && !view.setup)
    next = moveSlot(next, state.slot, slot);
  // The agent opened a setup from a chat with no server id: the chat goes on in it.
  if (sameChat && slot === SETUP_SLOT)
    next = moveSlot(next, sessionSlot(view.sessionKey), slot);
  return show(next, slot, view, storage);
}

/** The server gave a chat its id, on screen or while another chat shows: its draft goes along. */
export function adoptChat(
  state: DraftsState,
  sessionKey: string,
  conversationId: string,
): DraftsState {
  const own = sessionSlot(sessionKey);
  const from = state.slots[own] || state.sessionKey !== sessionKey ? own : state.slot;
  return moveSlot(state, from, chatSlot(conversationId));
}

/** Give the new chat's draft to a saved chat. The draft keeps its id, so its files and running work go along. */
export function giveNewDraft(state: DraftsState, conversationId: string): DraftsState {
  const slot = chatSlot(conversationId);
  const next = moveSlot(state, NEW_CHAT_SLOT, slot);
  return next.slot === slot ? { ...next, shown: next.slots[slot]! } : next;
}

/** The setup chat on screen starts again with no server id and keeps its draft. */
export function restartSetup(state: DraftsState): DraftsState {
  return moveSlot(state, state.slot, SETUP_SLOT);
}

/** Change one draft. A draft that is gone stays gone. */
export function patchDraft(
  state: DraftsState,
  id: string,
  patch: (draft: ComposerDraft) => Partial<ComposerDraft>,
): DraftsState {
  const draft = state.drafts[id];
  if (!draft) return state;
  return { ...state, drafts: { ...state.drafts, [id]: { ...draft, ...patch(draft) } } };
}

// A card that joins or leaves the draft trims the space around the typed text.
const typedIn = (text: string) => splitPastes(text).text.trim();

/**
 * A draft with a text that a program wrote. Words or a card after the typed
 * text keep the tags, which move with it; any other change makes it plain text.
 * What stays of a text that the user did not write is still not the user's, and text that comes in
 * brings its own places.
 */
export function withText({ text, modelTags, modelParts }: ComposerDraft, message: Message): ComposerDraft {
  const next = asWritten(message).text;
  const keeps = typedIn(next).startsWith(typedIn(text));
  return {
    text: next,
    modelTags: keeps ? restoreTags(next, moveTags(text, modelTags, typedIn), typedIn) : [],
    modelParts: updatedParts({ text, modelParts }, message),
  };
}

/** Two drafts as one, a blank line between them. The cards of a draft stay at its end, so the one with cards comes last. */
export function joinDrafts(first: ComposerDraft, last: ComposerDraft): ComposerDraft {
  const { text, modelParts } = joinWritten([first, last], "\n\n");
  const moved = shiftTags(last.modelTags, text.length - last.text.length);
  return {
    text,
    modelTags: tagRecords(placedTags(text, [...first.modelTags, ...moved])),
    modelParts,
  };
}

/** Drop the draft of a chat that is gone. The chat on screen gets an empty one. */
export function dropSlot(state: DraftsState, slot: string): DraftsState {
  const { [slot]: id, ...slots } = state.slots;
  if (!id) return state;
  const { [id]: _gone, ...drafts } = state.drafts;
  const next = { ...state, slots, drafts };
  if (state.slot !== slot) return next;
  const opened = openSlot(next, slot, null);
  return { ...opened, shown: opened.slots[slot]! };
}

/** Write the drafts that changed since `before`, and delete those that left their slot. */
export function saveDrafts(
  before: DraftsState | null,
  state: DraftsState,
  storage: DraftStorage | null,
): void {
  if (!state.owner) return;
  const saved = before?.owner === state.owner ? before : null;
  for (const [slot, id] of Object.entries(state.slots)) {
    const draft = state.drafts[id]!;
    const old = saved?.slots[slot];
    if (old ? saved!.drafts[old] !== draft : draft !== EMPTY)
      writeDraft(storage, state.owner, slot, draft);
  }
  for (const slot of Object.keys(saved?.slots ?? {}))
    if (!state.slots[slot]) writeDraft(storage, state.owner, slot, EMPTY);
}
