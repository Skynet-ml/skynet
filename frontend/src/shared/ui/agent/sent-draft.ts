import { pairOriginals } from "./file-originals";
import { splitLineComments, type LineComment } from "./line-comments";
import type { MediaAttachment } from "./media-attachments";
import type { ModelParts } from "./model-parts";
import { joinPastes, splitPastes } from "./pasted-text";
import { typedParts, typedTags } from "./tagged-content";
import type { AgentMessage, ModelTag } from "./types";

/** What a sent message puts back in a composer. */
export function sentDraft(message: AgentMessage): {
  tags: readonly ModelTag[];
  /** The places in `draft` that the user did not write. */
  parts: ModelParts;
  draft: string;
  comments: LineComment[];
  media: readonly MediaAttachment[];
} {
  const { rest, comments } = splitLineComments(message.content);
  const split = splitPastes(rest);
  const media = [...(message.media ?? [])];
  // A file sent before SKY-782 has no card id: it pairs with its original by name.
  const loose = media.filter((m) => m.kind === "document" && !m.card);
  const pairs = pairOriginals(
    split.files.map((f) => (f.id ? { name: "" } : f)),
    loose,
  );
  const files = split.files.map((file, i) => {
    const original =
      pairs[i] ?? media.find((m) => m.kind === "document" && m.card && m.card === file.id);
    if (!original) return file;
    const id = original.card ?? crypto.randomUUID();
    // The server can store a file under a changed name; the card's path holds that name.
    const stored = /^path: attachments\/[^/]+\/(.+)/.exec(file.text)?.[1];
    media[media.indexOf(original)] = { ...original, card: id, name: stored ?? original.name };
    return { ...file, id };
  });
  return {
    // `joinPastes` puts the text first, so the places of the tags and parts are the same in `draft`.
    tags: typedTags(message.content, message.modelTags),
    parts: typedParts(message.content, message.modelParts),
    draft: joinPastes({ ...split, files }),
    // The turns after the message can move a line. Only a changes card gives a comment a quote,
    // and its newer diffs cannot place a comment that comes back without its origin.
    comments: comments.map((c) => (c.quote === undefined ? c : { ...c, changed: true })),
    media,
  };
}
