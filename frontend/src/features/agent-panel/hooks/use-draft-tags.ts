import * as React from "react";

import {
  NO_PARTS,
  carriedParts,
  movedParts,
  restoredParts,
  type ModelParts,
} from "@/shared/ui/agent/model-parts";
import { moveTags, restoreTags } from "@/shared/ui/agent/model-tags";
import { splitPastes } from "@/shared/ui/agent/pasted-text";
import type { ModelTag } from "@/shared/ui/agent/types";

const NO_TAGS: readonly ModelTag[] = [];

const typedIn = (draft: string) => splitPastes(draft).text.trim();

/**
 * The models that a composer's draft tags. Give `modelTags` and `modelParts` to the composer, and
 * call `setModelTags` with what its `onChange` gives.
 *
 * The tags belong to one typed text. When something else changes that text, they go away, so a
 * text that a program put in the draft tags nothing. The space around the text does not count,
 * because a card that joins or leaves the draft trims it: the tags then move with the text.
 * `modelParts` are the places that the user did not write: what stays of that text in a changed
 * draft keeps them.
 */
export function useDraftTags(draft: string) {
  const [record, setRecord] = React.useState<{
    typed: string;
    tags: readonly ModelTag[];
    parts: ModelParts;
  }>(() => ({
    typed: typedIn(draft),
    tags: NO_TAGS,
    parts: NO_PARTS,
  }));
  const typed = React.useMemo(() => typedIn(draft), [draft]);
  const holds = record.typed === typed;
  const parts = React.useMemo(
    () =>
      holds
        ? record.parts
        : carriedParts({ text: record.typed, modelParts: record.parts }, typed),
    [holds, record, typed],
  );
  if (!holds) setRecord({ typed, tags: NO_TAGS, parts });
  const setModelTags = React.useCallback(
    (text: string, tags: readonly ModelTag[] = NO_TAGS, modelParts: ModelParts = NO_PARTS) => {
      setRecord({
        typed: typedIn(text),
        tags: moveTags(text, tags, typedIn),
        parts: movedParts(text, modelParts, typedIn),
      });
    },
    [],
  );
  const modelTags = React.useMemo(
    () => (holds && record.tags.length ? restoreTags(draft, record.tags, typedIn) : NO_TAGS),
    [draft, holds, record.tags],
  );
  const modelParts = React.useMemo(() => restoredParts(draft, parts, typedIn), [draft, parts]);
  return { modelTags, modelParts, setModelTags };
}
