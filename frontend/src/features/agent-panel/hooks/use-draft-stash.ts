"use client";

import * as React from "react";

import { DRAFTS_CLEARED_EVENT, draftStorage } from "@/shared/lib/composer-draft-storage";
import type { DraftStash } from "@/shared/ui/agent/draft-stash";

import { recordKey } from "../lib/composer-drafts";
import { parseStash, removeStashed, stashDraft } from "../lib/stored-stash";

const CHANGED_EVENT = "composer-stash:changed";
// Another window sends `storage`; this one sends the other two.
const EVENTS = ["storage", CHANGED_EVENT, DRAFTS_CLEARED_EVENT];

function subscribe(changed: () => void) {
  for (const name of EVENTS) window.addEventListener(name, changed);
  return () => {
    for (const name of EVENTS) window.removeEventListener(name, changed);
  };
}

/** The user's stashed drafts, the same ones in every chat; undefined until the owner is known. */
export function useDraftStash(owner: string | null): DraftStash | undefined {
  const key = owner ? recordKey(owner, "stash") : null;
  const read = () => {
    try {
      return key ? (draftStorage()?.getItem(key) ?? null) : null;
    } catch {
      return null;
    }
  };
  const saved = React.useSyncExternalStore(subscribe, read, () => null);
  return React.useMemo(() => {
    if (!key) return undefined;
    const changed = () => window.dispatchEvent(new Event(CHANGED_EVENT));
    return {
      entries: parseStash(saved),
      save: (draft) => {
        const result = stashDraft(draftStorage(), key, draft);
        changed();
        return result;
      },
      remove: (id) => {
        removeStashed(draftStorage(), key, id);
        changed();
      },
    };
  }, [key, saved]);
}
