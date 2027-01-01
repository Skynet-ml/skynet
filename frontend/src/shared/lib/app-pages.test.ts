/** Contract: every navigable route is in the page registry that feeds Cmd+K search. */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import { APP_PAGES, searchablePages } from "./app-pages.ts";

const appRoot = path.join(process.cwd(), "src", "app");
const enCatalog = JSON.parse(
  fs.readFileSync(path.join(process.cwd(), "..", "i18n", "locales", "ui", "en.json"), "utf8"),
) as Record<string, string>;

// Routes a signed-in user never navigates to by name. /chat has its own
// search action in global-search.tsx, shown only while the agent is enabled.
// /new only opens a prompt link.
const NOT_SEARCHABLE = new Set(["/login", "/desktop/link", "/mcp/authorize", "/chat", "/new"]);

function staticRoutes(dir: string, segments: string[] = []): string[] {
  const routes: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.isFile() && entry.name === "page.tsx") {
      routes.push(`/${segments.join("/")}`);
    } else if (entry.isDirectory() && !entry.name.startsWith("[") && !entry.name.startsWith("_")) {
      // Route groups like "(dashboard)" don't add a URL segment.
      const next = entry.name.startsWith("(") ? segments : [...segments, entry.name];
      routes.push(...staticRoutes(path.join(dir, entry.name), next));
    }
  }
  return routes;
}

test("every static route is registered for search", () => {
  const registered = new Set(APP_PAGES.map((page) => page.href.split("?")[0]));
  const missing = staticRoutes(appRoot).filter(
    (route) => !NOT_SEARCHABLE.has(route) && !registered.has(route),
  );
  assert.deepEqual(missing, [], `add these routes to APP_PAGES in app-pages.ts: ${missing}`);
});

test("every registry message key exists in the English catalog", () => {
  for (const page of APP_PAGES) {
    const keys = [
      page.keywordsKey,
      page.descriptionKey,
      "key" in page.label ? page.label.key : undefined,
    ];
    for (const key of keys) {
      if (key) assert.ok(enCatalog[key], `${page.id}: missing message key ${key}`);
    }
  }
});

test("page ids are unique", () => {
  const ids = APP_PAGES.map((page) => page.id);
  assert.equal(new Set(ids).size, ids.length);
});

test("downloads follows Storage before the legal pages in global search", () => {
  const ids = APP_PAGES.map((page) => page.id);
  const storage = ids.indexOf("storage");
  assert.ok(storage >= 0);
  assert.deepEqual(ids.slice(storage, storage + 4), ["storage", "download", "terms", "privacy"]);
});

test("the Mac app search hides Storage only for the Mac's own data, hosted search lists every page", () => {
  const localOnly = APP_PAGES.filter((page) => page.localOnly).length;
  const localIds = searchablePages(true, false, true).map((page) => page.id);
  assert.ok(!localIds.includes("download"));
  assert.ok(!localIds.includes("storage"));
  assert.ok(!localIds.includes("submit"));
  assert.equal(localIds.length, APP_PAGES.length - 3);
  const webIds = searchablePages(true, true, true).map((page) => page.id);
  assert.ok(!webIds.includes("download"));
  assert.ok(webIds.includes("storage"));
  assert.equal(webIds.length, APP_PAGES.length - 2 - localOnly);
  assert.deepEqual(
    searchablePages(false, false, true),
    APP_PAGES.filter((page) => page.id !== "submit" && !page.localOnly),
  );
});

test("Issues shows only for the Mac's own data", () => {
  const has = (local: boolean, web: boolean) =>
    searchablePages(local, web, true).some((page) => page.id === "issues");
  assert.deepEqual([has(true, false), has(true, true), has(false, false)], [true, false, false]);
});

test("Pull requests shows only for the Mac's own data", () => {
  const has = (local: boolean, web: boolean) =>
    searchablePages(local, web, true).some((page) => page.id === "pull-requests");
  assert.deepEqual([has(true, false), has(true, true), has(false, false)], [true, false, false]);
});

test("Workflows shows only for the Mac's own data", () => {
  const has = (local: boolean, web: boolean) =>
    searchablePages(local, web, true).some((page) => page.id === "workflows");
  assert.deepEqual([has(true, false), has(true, true), has(false, false)], [true, false, false]);
});

test("search finds New optimization only while the agent is off", () => {
  // Without the agent no chat opens the submit page, so search is a way in.
  for (const [local, web] of [
    [false, false],
    [true, false],
    [true, true],
  ] as const) {
    assert.ok(searchablePages(local, web, false).some((page) => page.id === "submit"));
    assert.ok(!searchablePages(local, web, true).some((page) => page.id === "submit"));
  }
  assert.deepEqual(
    searchablePages(false, false, false),
    APP_PAGES.filter((page) => !page.localOnly),
  );
  // The sidebar list never shows it: its New row opens the page in both states.
  assert.ok(!APP_PAGES.find((page) => page.id === "submit")!.sidebar);
});

test("search in a paired browser lists only the pages that it can use", () => {
  assert.deepEqual(
    searchablePages(true, false, true, true).map((page) => page.id),
    ["issues", "pull-requests", "workflows", "terms", "privacy", "blog"],
  );
});
