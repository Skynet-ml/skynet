import * as React from "react";

import { splitPastes } from "@/shared/ui/agent/pasted-text";
import type { ModelTag } from "@/shared/ui/agent/types";

const NO_TAGS: readonly ModelTag[] = [];

/**
 * The models that a composer's draft tags, for a new message and for an edited one. Give
 * `modelTags` to the composer, and call `setModelTags` with each text and tags from its `onChange`.
 *
 * The tags belong to one typed text. When something else changes that text, they go away, so a
 * text that a program put in the draft tags nothing. `openingTags` are the tags of the first draft.
 */
export function useDraftTags(draft: string, openingTags: readonly ModelTag[] = NO_TAGS) {
  const [record, setRecord] = React.useState(() => ({
    typed: splitPastes(draft).text,
    tags: openingTags,
  }));
  const typed = React.useMemo(() => splitPastes(draft).text, [draft]);
  const holds = record.typed === typed;
  if (!holds) setRecord({ typed, tags: NO_TAGS });
  const setModelTags = React.useCallback((text: string, tags: readonly ModelTag[] = NO_TAGS) => {
    setRecord({ typed: splitPastes(text).text, tags });
  }, []);
  return { modelTags: holds ? record.tags : NO_TAGS, setModelTags };
}
