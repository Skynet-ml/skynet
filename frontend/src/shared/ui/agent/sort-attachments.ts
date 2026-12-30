import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";

import { MAX_ATTACHMENT_MB, describeAttachments } from "./file-attachments";
import { isUnsupportedImage, mediaKind } from "./media-attachments";
import { attachedFile, type AttachedFile } from "./pasted-text";

/**
 * Split picked, pasted or dropped files into media, which show as tiles, and
 * file cards. A toast names each file that cannot be attached.
 *
 * Args:
 *   picked: The files.
 *   takesMedia: The host stores images, video and audio; else each is a file card.
 */
export function sortAttachments(
  picked: readonly File[],
  takesMedia: boolean,
): { media: File[]; cards: Array<{ file: File; card: AttachedFile & { id: string } }> } {
  const rest = picked.filter((file) => !isUnsupportedImage(file));
  for (const file of picked)
    if (isUnsupportedImage(file)) toast.error(msg("agent.media.unsupported", { name: file.name }));
  const media = takesMedia ? rest.filter((file) => mediaKind(file)) : [];
  const read = describeAttachments(rest.filter((file) => !media.includes(file)));
  for (const name of read.tooLarge)
    toast.error(msg("agent.composer.attach_too_large", { name, max_mb: MAX_ATTACHMENT_MB }));
  return {
    media,
    cards: read.attached.map(({ file, name, text }) => ({ file, card: attachedFile(name, text) })),
  };
}
