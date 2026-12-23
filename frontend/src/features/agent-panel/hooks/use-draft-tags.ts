import * as React from "react";

import { moveTags, restoreTags } from "@/shared/ui/agent/model-tags";
import { splitPastes } from "@/shared/ui/agent/pasted-text";
import type { ModelTag } from "@/shared/ui/agent/types";

const NO_TAGS: readonly ModelTag[] = [];

const typedIn = (draft: string) => splitPastes(draft).text.trim();

/**
 * The models that a composer's draft tags, for a new message and for an edited one. Give
 * `modelTags` to the composer, and call `setModelTags` with each text and tags from its `onChange`.
 *
 * The tags belong to one typed text. When something else changes that text, they go away, so a
 * text that a program put in the draft tags nothing. The space around the text does not count,
 * because a card that joins or leaves the draft trims it: the tags then move with the text.
 * `openingTags` are the tags of the first draft.
 */
export function useDraftTags(draft: string, openingTags: readonly ModelTag[] = NO_TAGS) {
  const [record, setRecord] = React.useState<{ typed: string; tags: readonly ModelTag[] }>(() => ({
    typed: typedIn(draft),
    tags: moveTags(draft, openingTags, typedIn),
  }));
  const typed = React.useMemo(() => typedIn(draft), [draft]);
  const holds = record.typed === typed;
  if (!holds) setRecord({ typed, tags: NO_TAGS });
  const setModelTags = React.useCallback((text: string, tags: readonly ModelTag[] = NO_TAGS) => {
    setRecord({ typed: typedIn(text), tags: moveTags(text, tags, typedIn) });
  }, []);
  const modelTags = React.useMemo(
    () => (holds && record.tags.length ? restoreTags(draft, record.tags, typedIn) : NO_TAGS),
    [draft, holds, record.tags],
  );
  return { modelTags, setModelTags };
}
