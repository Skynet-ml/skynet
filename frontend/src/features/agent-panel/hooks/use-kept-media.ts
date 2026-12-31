"use client";

import * as React from "react";

import { rememberSource, sourceOf } from "@/features/snap-shot/sources";
import type { SnapShotSource } from "@/features/local-engine/types";
import { draftStorage } from "@/shared/lib/composer-draft-storage";
import { ChatMediaError, knownMedia, rememberMedia, resolveChatMediaUrl, type StoredMedia } from "../lib/chat-media";
import { NEW_CHAT_SLOT, chatSlot, recordKey } from "../lib/composer-drafts";
import type { ChatMediaDraft } from "./use-chat-media";

/** The windows' texts fill the storage first, so they go first. */
const MAX_CHARS = 500_000;

type KeptFile = StoredMedia & { source?: SnapShotSource };

function read(key: string): KeptFile[] {
  try {
    const saved: unknown = JSON.parse(draftStorage()?.getItem(key) ?? "null");
    return Array.isArray(saved) ? (saved as KeptFile[]).filter((file) => typeof file?.id === "string" && typeof file.name === "string") : [];
  } catch {
    return [];
  }
}

function write(key: string, files: readonly KeptFile[]): void {
  const storage = draftStorage();
  try {
    if (files.length === 0) return storage?.removeItem(key);
    const full = JSON.stringify(files);
    const small = () => JSON.stringify(files.map(({ id, name, kind }) => ({ id, name, kind })));
    storage?.setItem(key, full.length > MAX_CHARS ? small() : full);
  } catch {
    // Full or blocked storage: the files stay in the draft for this page.
  }
}

/** False when the store no longer has the file. A file that does not answer now can answer later. */
const exists = (file: KeptFile) =>
  resolveChatMediaUrl({ ...file, url: "" }).then(
    () => true,
    (error: unknown) => !(error instanceof ChatMediaError && error.status === 404),
  );

/**
 * Keep the pictures, videos and audio of the drafts over a restart, as the drafts keep their text.
 *
 * `chat` says which chat the draft on screen belongs to; null where nothing is kept.
 */
export function useKeptMedia(
  { states, adopt, holds }: Pick<ChatMediaDraft, "states" | "adopt" | "holds">,
  draftId: string,
  chat: { owner: string; conversationId: string | null; blank: boolean } | null,
): void {
  // An upload can end after the user opened another chat, so each draft keeps its own record.
  const keys = React.useRef(new Map<string, string>());
  const restoring = React.useRef(new Set<string>());
  // The key of now of each draft. A draft that is still restoring moves its record at the end.
  const wanted = React.useRef(new Map<string, string | null>());
  const seen = React.useRef(new Set<string>());
  const slot = chat && (chat.conversationId ? chatSlot(chat.conversationId) : chat.blank ? NEW_CHAT_SLOT : null);
  // It ends as the key of the text does, so a deleted chat takes both along.
  const key = chat && slot ? recordKey(chat.owner, `media:${slot}`) : null;

  const move = (id: string, to: string | null) => {
    const before = keys.current.get(id);
    if (before === (to ?? undefined)) return;
    if (before) write(before, []);
    if (to) {
      for (const [other, its] of keys.current) if (its === to) keys.current.delete(other);
      keys.current.set(id, to);
    } else keys.current.delete(id);
  };

  const restore = React.useEffectEvent(async (id: string, from: string) => {
    const saved = read(from);
    if (saved.length === 0 || holds(id)) return;
    restoring.current.add(id);
    const found = await Promise.all(saved.map(exists));
    restoring.current.delete(id);
    // Another draft took the record over, and restores it.
    if (keys.current.get(id) !== from) return;
    // The chat went away, or the user signed out, during the check.
    const gone = read(from).length === 0;
    move(id, wanted.current.get(id) ?? null);
    if (gone) return;
    const files = saved.filter((_, index) => found[index]);
    if (files.length === 0) {
      const record = keys.current.get(id);
      if (record) write(record, []);
      return;
    }
    for (const { source, ...file } of files) {
      rememberMedia(file);
      if (source) rememberSource(file.name, source);
    }
    adopt(files.map(({ id: file, name, kind }) => ({ id: file, name, kind, url: "" })), id);
  });

  React.useEffect(() => {
    wanted.current.set(draftId, key);
    if (!restoring.current.has(draftId)) move(draftId, key);
    if (!key || seen.current.has(draftId)) return;
    seen.current.add(draftId);
    void restore(draftId, key);
  }, [draftId, key]);

  React.useEffect(() => {
    for (const [id, record] of keys.current) {
      if (restoring.current.has(id)) continue;
      const files = states(id, []).flatMap((file): KeptFile[] => {
        const media = file.id ? knownMedia(file.id) : undefined;
        if (!media) return [];
        const source = sourceOf(media.name);
        return [{ id: media.id, name: media.name, kind: media.kind, ...(source ? { source } : {}) }];
      });
      write(record, files);
    }
  }, [states, draftId, key]);
}
