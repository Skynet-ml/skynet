import * as React from "react";

import { withPins, type TaggableModel, type TagPins } from "@/shared/ui/agent/model-tags";
import { contentPins, editedTags, sentPins, unclearEditedTag } from "@/shared/ui/agent/tagged-content";
import type { AgentMessage } from "@/shared/ui/agent/types";

/**
 * The models that a composer's draft tags, for a new message and for an edited one. `models` are
 * the ones "@" lists, or undefined when the chat has no tags. `sent` is the message under edit, as
 * its draft opened; give the same object on each render.
 *
 * A name in the draft keeps the model it was written for, also after a cut or an undo. Only a new
 * pick, a recalled message or a fork gives it another one, through `setPins`.
 */
export function useDraftTags<T extends TaggableModel>(
  draft: string,
  models: readonly T[] | undefined,
  sent?: Pick<AgentMessage, "content" | "modelTags">,
) {
  const [pins, setPins] = React.useState<TagPins>(() => sentPins(sent));
  const modelTags = React.useMemo(
    () => editedTags(sent, draft, models, pins),
    [sent, draft, models, pins],
  );
  const unclearModel = React.useMemo(
    () => (models ? unclearEditedTag(sent, draft, models, pins) : null),
    [sent, draft, models, pins],
  );
  const nextPins = React.useMemo(
    () => contentPins(draft, models ?? [], pins),
    [draft, models, pins],
  );
  if (JSON.stringify(nextPins) !== JSON.stringify(pins)) setPins(nextPins);
  const composerModels = React.useMemo(() => models && withPins(models, pins), [models, pins]);
  return { modelTags, unclearModel, composerModels, setPins };
}
