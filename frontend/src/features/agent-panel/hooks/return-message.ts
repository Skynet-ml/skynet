import type { LineComment } from "@/shared/ui/agent/line-comments";
import type { MediaAttachment } from "@/shared/ui/agent/media-attachments";
import { appendSent, sentDraft } from "@/shared/ui/agent/sent-draft";
import type { AgentMessage } from "@/shared/ui/agent/types";

import type { ComposerDrafts } from "./use-composer-drafts";

/** The parts of the composer that take a sent message back. */
export interface MessageReturn {
  drafts: Pick<ComposerDrafts, "draftId" | "hasDraft" | "patchDraftOf">;
  adoptMedia: (media: readonly MediaAttachment[], draftId: string) => void;
  /** Adds a line comment to the draft on screen. */
  addComment?: (comment: LineComment) => void;
}

/** Put a sent message back in the composer, after the text that is already there. */
export function returnMessage(
  { drafts, adoptMedia, addComment }: MessageReturn,
  message: AgentMessage,
): void {
  const { draftId } = drafts;
  const sent = sentDraft(message);
  drafts.patchDraftOf(draftId, (draft) => {
    const next = appendSent(
      { text: draft.text, tags: draft.modelTags, parts: draft.modelParts },
      sent,
    );
    return { text: next.text, modelTags: next.tags, modelParts: next.parts };
  });
  adoptMedia(sent.media, draftId);
  for (const comment of sent.comments) addComment?.(comment);
}
