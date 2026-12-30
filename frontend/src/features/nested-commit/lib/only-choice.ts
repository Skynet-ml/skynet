import type { RepositoryChoice } from "../types";

/**
 * The repository that the user does not have to choose: the only one with something to do.
 *
 * With nothing to do anywhere it is the main one, and with more than one the user chooses.
 */
export function onlyChoice(repositories: readonly RepositoryChoice[]): string | null {
  const open = repositories.filter((repository) => repository.open);
  if (open.length === 0) return "";
  return open.length === 1 && open[0] ? open[0].path : null;
}
