/** Model tags in a whole message, which also holds pasted text, files and line comments. */

import { joinLineComments, splitLineComments } from "./line-comments";
import {
  modelTagsIn,
  storedModels,
  tagPinsIn,
  unclearTagIn,
  withPins,
  withStoredTags,
  type TaggableModel,
  type TagPins,
} from "./model-tags";
import { joinPastes, splitPastes } from "./pasted-text";
import type { ModelTag } from "./types";

type Sent = { content: string; modelTags?: readonly ModelTag[] } | undefined;

const NO_PINS: TagPins = {};
const typedText = (content: string) => splitPastes(splitLineComments(content).rest).text;
const taggable = (models: readonly TaggableModel[], pins: TagPins) =>
  withPins(
    models.filter((model) => !model.signedOut),
    pins,
  );

/** The models that the typed text tags. A pasted text or a file tags nothing. */
export function contentTags(
  content: string,
  models: readonly TaggableModel[],
  pins: TagPins = NO_PINS,
): ModelTag[] {
  return modelTagsIn(typedText(content), taggable(models, pins));
}

/** The first tag in the typed text whose model or effort the list does not have: do not send it. */
export function unclearTag(
  content: string,
  models: readonly TaggableModel[],
  pins: TagPins = NO_PINS,
): string | null {
  return unclearTagIn(typedText(content), taggable(models, pins));
}

/** The pins of a draft: those from before, also when their text is gone, and the typed text's own. */
export function contentPins(
  content: string,
  models: readonly TaggableModel[],
  pins: TagPins = NO_PINS,
): TagPins {
  return { ...pins, ...tagPinsIn(typedText(content), taggable(models, pins)) };
}

/** The pins of a sent message, for its text in a composer. */
export function sentPins(sent: Sent): TagPins {
  if (!sent?.modelTags?.length) return NO_PINS;
  const text = typedText(taggedContent(sent.content, sent.modelTags));
  return tagPinsIn(text, storedModels(sent.modelTags, text));
}

// A plain resend keeps the stored tags, also of a message from before the tags were text. A new
// pick can write the same text for another host.
const isResend = (sent: Sent, content: string, pins: TagPins) =>
  sent?.content.trim() === content.trim() &&
  Object.entries(sentPins(sent)).every(([name, value]) => pins[name] === value);
// An empty list says nothing about a model, so then the stored tags stand.
const editModels = (sent: Sent, models: readonly TaggableModel[]) =>
  models.length || !sent?.modelTags
    ? models
    : storedModels(sent.modelTags, typedText(taggedContent(sent.content, sent.modelTags)));

/** The tags of an edited message. Each stored tag keeps its host; `pins` are the edit's own. */
export function editedTags(
  sent: Sent,
  content: string,
  models: readonly TaggableModel[] = [],
  pins: TagPins = sentPins(sent),
): readonly ModelTag[] {
  if (isResend(sent, content, pins)) return sent?.modelTags ?? [];
  return contentTags(content, editModels(sent, models), pins);
}

/** The first tag of an edited message whose model or effort is not available: do not send it. */
export function unclearEditedTag(
  sent: Sent,
  content: string,
  models: readonly TaggableModel[] = [],
  pins: TagPins = sentPins(sent),
): string | null {
  if (isResend(sent, content, pins)) return null;
  return unclearTag(content, editModels(sent, models), pins);
}

/** A sent message's content with its stored tags in the typed text, ready to edit. */
export function taggedContent(content: string, tags: readonly ModelTag[] | undefined): string {
  if (!tags?.length) return content;
  const { rest, comments } = splitLineComments(content);
  const split = splitPastes(rest);
  const text = withStoredTags(split.text, tags);
  return text === split.text ? content : joinLineComments(joinPastes({ ...split, text }), comments);
}
