import type { IssueReaction, IssueReactionContent } from "@/features/local-engine/types";
import type { MessageKey } from "@/shared/lib/messages";

/** The reactions in the order of the engine. */
export const REACTIONS: ReadonlyArray<{
  content: IssueReactionContent;
  emoji: string;
  nameKey: MessageKey;
}> = [
  { content: "thumbs-up", emoji: "👍", nameKey: "issues.reaction.thumbs_up" },
  { content: "thumbs-down", emoji: "👎", nameKey: "issues.reaction.thumbs_down" },
  { content: "laugh", emoji: "😄", nameKey: "issues.reaction.laugh" },
  { content: "hooray", emoji: "🎉", nameKey: "issues.reaction.hooray" },
  { content: "confused", emoji: "😕", nameKey: "issues.reaction.confused" },
  { content: "heart", emoji: "❤️", nameKey: "issues.reaction.heart" },
  { content: "rocket", emoji: "🚀", nameKey: "issues.reaction.rocket" },
  { content: "eyes", emoji: "👀", nameKey: "issues.reaction.eyes" },
];

/** The reactions after this account adds or removes one. A second try changes nothing. */
export function withReaction(
  reactions: readonly IssueReaction[],
  content: IssueReactionContent,
  on: boolean,
): readonly IssueReaction[] {
  const now = reactions.find((one) => one.content === content);
  if ((now?.mine ?? false) === on) return reactions;
  if (!now) return [...reactions, { content, count: 1, people: [], mine: true }];
  return reactions
    .map((one) => (one === now ? { ...one, mine: on, count: one.count + (on ? 1 : -1) } : one))
    .filter(({ count }) => count > 0);
}
