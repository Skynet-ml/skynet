/** Which Git action the changes pane offers for a folder's state. */
import type { GitAction, GitStatus } from "./files-types";

export type GitStep = GitAction | "pull" | "init" | "publish";

const hasOpenPull = (status: GitStatus) => status.remote?.pullRequest?.state === "open";

/** Lists the actions that can work now, the most likely one first. */
export function gitSteps(status: GitStatus): GitStep[] {
  if (!status.isRepository) return ["init"];
  const { remote, hasRemote, branch } = status;
  const steps: GitStep[] = [];
  if (status.files.length > 0) {
    // Without a branch there is nothing to push; the commit still works.
    if (hasRemote && branch) {
      if (!hasOpenPull(status)) steps.push("commit_push_pr");
      // Work on the default branch does not start with a pull request.
      if (status.isDefaultBranch) steps.unshift("commit_push");
      else steps.push("commit_push");
    }
    // A push fails while the remote has newer commits.
    if (remote && remote.behind > 0) steps.unshift("commit");
    else steps.push("commit");
    if (!hasRemote && branch) steps.push("publish");
    return steps;
  }
  if (!branch) return steps;
  if (!hasRemote) return ["publish"];
  if (remote && remote.behind > 0) return remote.ahead > 0 ? steps : ["pull"];
  const unpushed = remote !== null && (!remote.hasUpstream || remote.ahead > 0);
  if (unpushed && !(status.isDefaultBranch && remote.ahead === 0)) steps.push("push");
  if (!status.isDefaultBranch && remote && !hasOpenPull(status) && remote.aheadOfDefault !== 0)
    steps.unshift("create_pr");
  return steps;
}

/** Whether the repository has a commit or a push to do. */
export const hasWork = (status: GitStatus) =>
  gitSteps(status).some((step) => step === "push" || makesCommit(step));

/** Whether the action makes a commit, so it asks for a message and files first. */
export const makesCommit = (step: GitStep) => step.startsWith("commit");
