import type { LinkedPullRequest } from "./files-types";

export const PULL_SORTS = ["updated", "ready", "blocked", "number"] as const;
export type PullSort = (typeof PULL_SORTS)[number];

/**
 * The linked pull requests of a chat in the order that the user chose. The engine sends the last updated first.
 * The layers of a stack stay together, and the layer that comes first gives the place of the stack.
 */
export function sortedPulls(
  pulls: readonly LinkedPullRequest[],
  sort: PullSort,
): readonly LinkedPullRequest[] {
  if (sort === "updated") return pulls;
  const rank = (pull: LinkedPullRequest) =>
    sort === "number" ? pull.number : sort === "ready" ? pull.readyRank : pull.blockedRank;
  return [...Map.groupBy(pulls, (pull) => pull.stack).values()]
    .map((stack) => ({ stack, rank: Math.min(...stack.map(rank)) }))
    .sort(
      (a, b) =>
        (sort === "number" ? a.stack[0]!.repository.localeCompare(b.stack[0]!.repository) : 0) ||
        a.rank - b.rank,
    )
    .flatMap(({ stack }) => stack);
}
