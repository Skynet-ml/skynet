/**
 * The app's page registry: one entry per destination a user can navigate to.
 *
 * The sidebar renders its nav from the `sidebar` entries and the Cmd+K search
 * indexes every entry, so a page added here shows up in both. The route
 * coverage test (`app-pages.test.ts`) fails when a static route under
 * `src/app` is missing from this list, which keeps search from going stale.
 *
 * Kept import-free (plain data, string message keys) so the Node unit test can
 * load it directly; labels and icons resolve in `app-pages-ui.ts`.
 */

export type AppPageId =
  | "dashboard"
  | "issues"
  | "pull-requests"
  | "workflows"
  | "analytics"
  | "data"
  | "submit"
  | "explore"
  | "storage"
  | "download"
  | "terms"
  | "privacy"
  | "blog";

export type AppPage = {
  id: AppPageId;
  href: string;
  /** A message key, or a glossary term (see `terms.ts`) shown sentence-cased. */
  label: { key: string } | { term: string };
  descriptionKey?: string;
  /** Space/comma separated search keywords, localized. */
  keywordsKey: string;
  /** Rendered in the sidebar nav, in registry order. */
  sidebar?: boolean;
  /**
   * No search entry while the agent ships: a new optimization starts in a
   * chat, which opens the page. Without the agent, search lists it.
   */
  unlisted?: boolean;
  /** Works on the data of this Mac, so the web and a Mac on the web account never show it. */
  localOnly?: boolean;
  /** Route prefixes that mark the sidebar item active (defaults to `href`). */
  match?: readonly string[];
};

export const APP_PAGES: readonly AppPage[] = [
  {
    id: "dashboard",
    href: "/",
    label: { key: "auto.features.sidebar.components.sidebar.literal.1" },
    keywordsKey: "app.shell.search.kw.dashboard",
    sidebar: true,
  },
  {
    id: "issues",
    href: "/issues",
    label: { key: "issues.title" },
    keywordsKey: "issues.title",
    sidebar: true,
    localOnly: true,
  },
  {
    id: "pull-requests",
    href: "/pull-requests",
    label: { key: "pull_requests.title" },
    keywordsKey: "pull_requests.title",
    sidebar: true,
    localOnly: true,
  },
  {
    id: "workflows",
    href: "/workflows",
    label: { key: "workflows.title" },
    keywordsKey: "workflows.title",
    sidebar: true,
    localOnly: true,
  },
  {
    id: "data",
    href: "/datasets",
    label: { key: "sidebar.nav.data" },
    keywordsKey: "app.shell.search.kw.data",
  },
  {
    id: "submit",
    href: "/submit",
    label: { term: "notificationNewOpt" },
    descriptionKey: "app.shell.search.new_optimization_description",
    keywordsKey: "app.shell.search.kw.new_optimization",
    unlisted: true,
  },
  {
    id: "explore",
    href: "/explore",
    label: { key: "sidebar.nav.explore" },
    keywordsKey: "app.shell.search.kw.explore",
    sidebar: true,
  },
  {
    id: "analytics",
    href: "/?tab=analytics",
    label: { key: "auto.features.dashboard.components.dashboardview.1" },
    keywordsKey: "app.shell.search.kw.analytics",
  },
  {
    id: "storage",
    href: "/storage",
    label: { key: "app.shell.search.storage" },
    keywordsKey: "app.shell.search.kw.storage",
  },
  {
    id: "download",
    href: "/download",
    label: { key: "downloads.title" },
    descriptionKey: "downloads.intro",
    keywordsKey: "downloads.search_keywords",
  },
  {
    id: "terms",
    href: "/terms",
    label: { key: "legal.terms_link" },
    keywordsKey: "app.shell.search.kw.terms",
  },
  {
    id: "privacy",
    href: "/privacy",
    label: { key: "legal.privacy_link" },
    keywordsKey: "app.shell.search.kw.privacy_policy",
  },
  {
    id: "blog",
    href: "/blog",
    label: { key: "blog.title" },
    keywordsKey: "app.shell.search.kw.blog",
  },
];

/** Whether a browser that used a pairing link can use the page. The proxy sends the others to the chats. */
export function worksPaired(page: Pick<AppPage, "id" | "localOnly">): boolean {
  return page.localOnly === true || page.id === "terms" || page.id === "privacy" || page.id === "blog";
}

/**
 * Return the pages that global search lists. The Mac app is the download
 * target, and its own data has no storage budget (SKY-1187), so Storage shows
 * there only while a linked Mac works on the web account.
 *
 * Args:
 *   localMode: Whether this is the Mac app.
 *   webData: Whether a linked Mac works on the web account.
 *   agent: Whether this build ships the generalist agent.
 *   paired: Whether this is a browser that used a pairing link.
 *
 * Returns:
 *   The searchable pages, in registry order.
 */
export function searchablePages(
  localMode: boolean,
  webData: boolean,
  agent: boolean,
  paired = false,
): readonly AppPage[] {
  const listed = APP_PAGES.filter(
    (page) => !(agent && page.unlisted) && !(page.localOnly && (!localMode || webData)),
  );
  if (paired) return listed.filter(worksPaired);
  if (!localMode) return listed;
  return listed.filter((page) => page.id !== "download" && (webData || page.id !== "storage"));
}

/** Split a localized keyword string into search terms. */
export function splitKeywords(value: string): string[] {
  return value.split(/[\s,،、，]+/).filter(Boolean);
}
