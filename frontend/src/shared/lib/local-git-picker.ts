/**
 * The Mac app's repository and branch pickers list GitHub with the Mac's own
 * git login once the user picks a git method in Settings → Connectors
 * (SKY-1257). Without a picked method, and on the web, they keep the
 * connector routes.
 */
import type { RepoHost } from "@/shared/lib/api";

/** How this Mac signs in to GitHub, as `GET /local/git-access` names it. */
export type GitMethod = "gh" | "credential_helper" | "ssh";

export const GIT_METHODS: readonly GitMethod[] = ["gh", "credential_helper", "ssh"];

/** The path of a picker list: the Mac's git for GitHub when a method is saved, else the connector. */
export function gitPickerPath(
  list: "repos" | "branches",
  host: RepoHost,
  method: GitMethod | null,
): string {
  return method && host === "github" ? `/local/git-access/${list}` : `/connectors/${host}/${list}`;
}

let saved: Promise<GitMethod | null> | null = null;

/**
 * The saved git method. `load` runs once; a failed read counts as no method
 * and is not kept, so the next picker call tries again.
 */
export function savedGitMethod(load: () => Promise<GitMethod | null>): Promise<GitMethod | null> {
  saved ??= load().catch(() => {
    saved = null;
    return null;
  });
  return saved;
}

/** Keep the method the user just saved, so the pickers use it without a new read. */
export function rememberGitMethod(method: GitMethod | null): void {
  saved = Promise.resolve(method);
}
