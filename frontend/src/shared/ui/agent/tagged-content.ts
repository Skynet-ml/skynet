/** Model tags in a whole message, which also holds pasted text, files and line comments. */

import { splitLineComments } from "./line-comments";
import { tagsWithin } from "./model-tags";
import { splitPastes } from "./pasted-text";
import type { ModelTag } from "./types";

/** The tags of a message, with their places in its typed text, as a composer shows that text. */
export function typedTags(content: string, tags: readonly ModelTag[] | undefined): ModelTag[] {
  if (!tags?.length) return [];
  return tagsWithin(splitPastes(splitLineComments(content).rest).text, content, tags);
}
