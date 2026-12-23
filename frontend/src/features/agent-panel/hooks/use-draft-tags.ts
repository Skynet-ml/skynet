import * as React from "react";

import { withPins, type TaggableModel, type TagPins } from "@/shared/ui/agent/model-tags";
import { splitPastes } from "@/shared/ui/agent/pasted-text";
import {
  contentPins,
  editedTags,
  sentPins,
  unclearEditedTag,
} from "@/shared/ui/agent/tagged-content";
import type { AgentMessage } from "@/shared/ui/agent/types";

const typed = (draft: string) => splitPastes(draft).text.trim();

/**
 * The models that a composer's draft tags, for a new message and for an edited one. `models` are
 * the ones "@" lists, or undefined when the chat has no tags. `sent` is the message under edit, as
 * its draft opened; give the same object on each render.
 */
export function useDraftTags<T extends TaggableModel>(
  draft: string,
  models: readonly T[] | undefined,
  sent?: Pick<AgentMessage, "content" | "modelTags">,
) {
  const [stored, setPins] = React.useState<TagPins>({});
  // The sent text has the sent pins, also when it comes back after a command or a recall.
  const pins = React.useMemo(
    () => (sent && typed(sent.content) === typed(draft) ? sentPins(sent) : stored),
    [sent, draft, stored],
  );
  const modelTags = React.useMemo(
    () => editedTags(sent, draft, models, pins),
    [sent, draft, models, pins],
  );
  const unclearModel = React.useMemo(
    () => (models ? unclearEditedTag(sent, draft, models, pins) : null),
    [sent, draft, models, pins],
  );
  // Each name in the draft keeps the model it was written for when the list changes.
  const nextPins = React.useMemo(
    () => contentPins(draft, models ?? [], pins),
    [draft, models, pins],
  );
  if (JSON.stringify(nextPins) !== JSON.stringify(stored)) setPins(nextPins);
  const composerModels = React.useMemo(() => models && withPins(models, pins), [models, pins]);
  return { modelTags, unclearModel, composerModels, setPins };
}
