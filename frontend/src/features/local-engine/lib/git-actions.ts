/** Which Git action the changes pane offers for a folder's state. */
import type { GitAction, GitStatus } from "./files-types";

export type GitStep = GitAction | "pull" | "init";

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
      steps.push("commit_push");
    }
    steps.push("commit");
    return steps;
  }
  if (!hasRemote || !branch) return steps;
  if (remote && remote.behind > 0) return remote.ahead > 0 ? steps : ["pull"];
  const unpushed = remote !== null && (!remote.hasUpstream || remote.ahead > 0);
  if (unpushed && !(status.isDefaultBranch && remote.ahead === 0)) steps.push("push");
  if (!status.isDefaultBranch && remote && !hasOpenPull(status) && remote.aheadOfDefault !== 0)
    steps.unshift("create_pr");
  return steps;
}

const NESTED: readonly GitStep[] = ["commit_push", "commit", "push"];

/** The steps for a repository below the chat's folder. The rest belongs to the chat's own repository. */
export const nestedSteps = (status: GitStatus): GitStep[] =>
  gitSteps(status).filter((step) => NESTED.includes(step));

/** Whether the action makes a commit, so it asks for a message and files first. */
export const makesCommit = (step: GitStep) => step.startsWith("commit");
