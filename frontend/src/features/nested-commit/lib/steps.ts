import type { CommitStep, RepositoryStatus } from "../types";

/** The steps a repository offers now, the main one first. */
export function stepsOf(repository: RepositoryStatus): CommitStep[] {
  const canPush = repository.hasRemote && repository.branch !== null;
  if (repository.files.length > 0) return canPush ? ["commit_push", "commit"] : ["commit"];
  return canPush && repository.ahead > 0 ? ["push"] : [];
}

/** The only repository with something to do. With more than one, the user chooses. */
export function onlyChoice(repositories: readonly RepositoryStatus[]): string | null {
  const open = repositories.filter((repository) => stepsOf(repository).length > 0);
  return open.length === 1 && open[0] ? open[0].path : null;
}
