/** The drafts that the user put aside, in the browser. A sign-out deletes them with the drafts. */
import type { DraftStorage } from "@/shared/lib/composer-draft-storage";
import type { StashedDraft, StashResult } from "@/shared/ui/agent/draft-stash";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { partsIn } from "../../../shared/ui/agent/model-parts.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { parseStoredModelTags } from "./stored-model-tags.ts";

/** At this count a new draft stays in the composer: the stash never drops an old one by itself. */
export const MAX_STASHED = 100;

/** The stash in its stored form, newest first. A broken entry is left out. */
export function parseStash(saved: string | null): StashedDraft[] {
  try {
    const entries: unknown = JSON.parse(saved ?? "[]");
    if (!Array.isArray(entries)) return [];
    return entries.flatMap((entry): StashedDraft[] => {
      const { id, text, tags, parts } = (entry ?? {}) as Record<string, unknown>;
      if (typeof id !== "string" || typeof text !== "string") return [];
      return [{ id, text, tags: parseStoredModelTags(tags) ?? [], parts: partsIn(text, parts) }];
    });
  } catch {
    return [];
  }
}

/** Add a draft. The caller clears the composer only on "saved". */
export function stashDraft(
  storage: DraftStorage | null,
  key: string,
  draft: Omit<StashedDraft, "id">,
): StashResult {
  try {
    if (!storage) return "failed";
    const entries = parseStash(storage.getItem(key));
    if (entries.length >= MAX_STASHED) return "full";
    storage.setItem(key, JSON.stringify([{ id: crypto.randomUUID(), ...draft }, ...entries]));
    return "saved";
  } catch {
    return "failed";
  }
}

export function removeStashed(storage: DraftStorage | null, key: string, id: string): void {
  try {
    const entries = parseStash(storage?.getItem(key) ?? null).filter((entry) => entry.id !== id);
    if (entries.length) storage?.setItem(key, JSON.stringify(entries));
    else storage?.removeItem(key);
  } catch {
    // Blocked storage: the entry stays, so no text is lost.
  }
}
