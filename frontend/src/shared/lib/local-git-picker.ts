/**
 * The Mac app's repository and branch pickers list GitHub with the Mac's own
 * git login, which the backend finds by itself: the gh login, then an SSH
 * key, then the credential helper (SKY-1265). Other hosts, and the web, keep
 * the connector routes.
 */
import type { RepoHost } from "@/shared/lib/api";

/** The path of a picker list: the Mac's git for GitHub in the Mac app, else the connector. */
export function gitPickerPath(list: "repos" | "branches", host: RepoHost, onMac: boolean): string {
  return onMac && host === "github" ? `/local/git-access/${list}` : `/connectors/${host}/${list}`;
}
