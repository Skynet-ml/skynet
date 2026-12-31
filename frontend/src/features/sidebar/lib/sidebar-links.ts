import type { DevicePrefs } from "@/shared/lib/device-prefs";

/** Tells if the user keeps the link of this page in the sidebar. Only two pages can be hidden. */
export const linkShown = (
  { sidebarIssues, sidebarPullRequests }: Pick<DevicePrefs, "sidebarIssues" | "sidebarPullRequests">,
  page: string,
) => (page === "issues" ? sidebarIssues : page === "pull-requests" ? sidebarPullRequests : true);
