import * as React from "react";

import { shiftTags, tagsWithin } from "@/shared/ui/agent/model-tags";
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
 */
export function useDraftTags(draft: string) {
  const [record, setRecord] = React.useState({ typed: "", tags: NO_TAGS });
  const typed = React.useMemo(() => typedIn(draft), [draft]);
  const holds = record.typed === typed;
  if (!holds) setRecord({ typed, tags: NO_TAGS });
  const setModelTags = React.useCallback((text: string, tags: readonly ModelTag[] = NO_TAGS) => {
    const own = typedIn(text);
    setRecord({ typed: own, tags: tagsWithin(own, text, tags) });
  }, []);
  const modelTags = React.useMemo(() => {
    const from = draft.indexOf(typed);
    return holds && record.tags.length && from >= 0 ? shiftTags(record.tags, from) : NO_TAGS;
  }, [draft, typed, holds, record.tags]);
  return { modelTags, setModelTags };
}
