/** Model tags in a whole message, which also holds pasted text, files and line comments. */

import { splitLineComments } from "./line-comments";
import { movedParts, type ModelParts } from "./model-parts";
import {
  modelTagKey,
  modelTokens,
  moveTags,
  placedTags,
  restoreTags,
  tagRecords,
  type ModelToken,
} from "./model-tags";
import { splitPastes } from "./pasted-text";
import type { ModelTag } from "./types";

const typedText = (content: string) => splitPastes(splitLineComments(content).rest).text;

/** The tags of a message, with their places in its typed text, as a composer shows that text. */
export function typedTags(content: string, tags: readonly ModelTag[] | undefined): ModelTag[] {
  return moveTags(content, tags, typedText);
}

/** The places in a message that the user did not write, with their places in its typed text. */
export function typedParts(content: string, parts: ModelParts | undefined): ModelParts {
  return movedParts(content, parts, typedText);
}

/**
 * The tags of a text that a program set: a file or a dictation joined the draft, or a sent message
 * came back. Each given tag stays while its own text stands in the typed text, and nothing adds a
 * tag. Only the user's typing or pick makes a new one, in the editor.
 */
export function standingTags(content: string, tags: readonly ModelTag[] | undefined): ModelTag[] {
  return restoreTags(content, typedTags(content, tags), typedText);
}

// A name in Markdown code is an example, not a tag.
const MAY_HAVE_CODE = /`|~~~|^(?: {4}|\t)/m;

/** The one place of a tag that was stored before tags had places; null when it is not certain. */
function onlyPlace(typed: string, tag: ModelTag): ModelToken | null {
  if (MAY_HAVE_CODE.test(typed)) return null;
  const { value, label, effort } = tag;
  const cut = label.lastIndexOf(" · ");
  const name = cut > 0 ? label.slice(0, cut) : undefined;
  const found = modelTokens(typed, [{ value, label, name, efforts: effort ? [effort] : [] }]);
  return found.length === 1 && modelTagKey(found[0]!.tag) === modelTagKey(tag) ? found[0]! : null;
}

/**
 * The tags of a stored message. A tag from before the places gets its place when its "@name"
 * stands once in the typed text and no other tag claims it. Any other tag goes away, so that the
 * message shows every tag that a Retry sends.
 */
export function storedTags(content: string, tags: readonly ModelTag[] | undefined): ModelTag[] {
  if (!tags?.length) return [];
  const typed = typedText(content);
  const old = tags.filter((tag) => !tag.at?.length).flatMap((tag) => onlyPlace(typed, tag) ?? []);
  const claimed = placedTags(typed, typedTags(content, tags));
  const certain = old.filter((place) =>
    [...old, ...claimed].every(
      (other) => other === place || other.end <= place.start || other.start >= place.end,
    ),
  );
  const places = [...claimed, ...certain].sort((a, b) => a.start - b.start);
  return restoreTags(content, tagRecords(places), typedText);
}
