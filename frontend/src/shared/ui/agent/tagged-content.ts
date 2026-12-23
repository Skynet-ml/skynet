/** Model tags in a whole message, which also holds pasted text, files and line comments. */

import { joinLineComments, splitLineComments } from "./line-comments";
import { modelTagsIn, withStoredModels, withStoredTags, type TaggableModel } from "./model-tags";
import { joinPastes, splitPastes } from "./pasted-text";
import type { ModelTag } from "./types";

/** The models that the typed text tags. A pasted text or a file tags nothing. */
export function contentTags(content: string, models: readonly TaggableModel[]): ModelTag[] {
  const text = splitPastes(splitLineComments(content).rest).text;
  return modelTagsIn(
    text,
    models.filter((model) => !model.signedOut),
  );
}

/** The tags of an edited message: its stored tags still count when their model left the list. */
export function editedTags(
  sent: { content: string; modelTags?: readonly ModelTag[] } | undefined,
  content: string,
  models: readonly TaggableModel[] = [],
): readonly ModelTag[] {
  const stored = sent?.modelTags ?? [];
  // A plain resend also keeps the tags of a message from before the tags were text.
  if (sent && sent.content.trim() === content.trim()) return stored;
  return contentTags(content, withStoredModels(stored, models));
}

/** A sent message's content with its stored tags in the typed text, ready to edit. */
export function taggedContent(content: string, tags: readonly ModelTag[] | undefined): string {
  if (!tags?.length) return content;
  const { rest, comments } = splitLineComments(content);
  const split = splitPastes(rest);
  const text = withStoredTags(split.text, tags);
  return text === split.text ? content : joinLineComments(joinPastes({ ...split, text }), comments);
}
