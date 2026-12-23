import { toast } from "react-toastify";

import { formatMsg, msg } from "@/shared/lib/messages";
import { joinLineComments, type LineComment } from "@/shared/ui/agent/line-comments";
import type { ModelMention } from "@/shared/ui/agent/file-mentions";
import { splitPastes, withFilePaths, type AttachedFile } from "@/shared/ui/agent/pasted-text";
import type { AgentMessage, ModelTag } from "@/shared/ui/agent/types";

import type { useChatMedia } from "./use-chat-media";

// The server refuses a message with more tags.
const MAX_MODEL_TAGS = 8;

/** The tags of a draft after a pick in its "@" menu; a full draft keeps its tags and says why. */
export function addModelTag(
  tags: readonly ModelTag[],
  { value, label }: ModelMention,
): readonly ModelTag[] {
  if (tags.some((tag) => tag.value === value)) return tags;
  if (tags.length >= MAX_MODEL_TAGS) {
    toast.info(formatMsg("agent.model_tags.limit", { count: MAX_MODEL_TAGS }));
    return tags;
  }
  return [...tags, { value, label }];
}

/** A draft that is ready to send: its message, its file cards, and its stored files and tags. */
interface ComposedTurn {
  message: string;
  files: AttachedFile[];
  media: NonNullable<AgentMessage["media"]>;
  options: Pick<AgentMessage, "media" | "modelTags"> | undefined;
}

/**
 * What a composer's draft sends, for a new message and for an edited one. Null
 * when the draft must wait, which a toast explains, or has nothing to send.
 */
export function composeTurn({
  draft,
  chatMedia,
  staging,
  lineComments,
  modelTags,
  compacting,
}: {
  draft: string;
  chatMedia: Pick<ReturnType<typeof useChatMedia>, "ready" | "blocked" | "filePaths">;
  /** Whether the draft's dataset still uploads its rows. */
  staging: (draft: string) => boolean;
  lineComments: readonly LineComment[];
  modelTags: readonly ModelTag[];
  /** Whether a manual /compact runs. */
  compacting: boolean;
}): ComposedTurn | null {
  const trimmed = draft.trim();
  const files = splitPastes(draft).files;
  const media = chatMedia.ready(files);
  if (media === null) {
    toast.info(chatMedia.blocked(files) ?? msg("agent.media.uploading"));
    return null;
  }
  if (staging(draft)) {
    toast.info(msg("agent.media.uploading"));
    return null;
  }
  if (!trimmed && lineComments.length === 0 && media.length === 0) return null;
  // A manual /compact holds text only, so a turn with files waits in the
  // composer; check it here, as the dataset's send goes after a render.
  if (compacting && media.some((m) => m.kind !== "document")) {
    toast.info(msg("agent.media.wait_compact"));
    return null;
  }
  if (compacting && modelTags.length) {
    toast.info(msg("agent.model_tags.wait_compact"));
    return null;
  }
  // Each file card names its stored file's path, where the agent reads it (SKY-781).
  const paths = chatMedia.filePaths(splitPastes(trimmed).files);
  return {
    message: joinLineComments(withFilePaths(trimmed, paths), lineComments),
    files,
    media,
    options:
      media.length || modelTags.length
        ? {
            ...(media.length ? { media } : {}),
            ...(modelTags.length ? { modelTags } : {}),
          }
        : undefined,
  };
}
