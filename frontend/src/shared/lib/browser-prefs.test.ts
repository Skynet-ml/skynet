/** The browser choices: how they are read and stored, and the pages the user opened last. */

import assert from "node:assert/strict";
import path from "node:path";
import test, { beforeEach } from "node:test";
import { fileURLToPath } from "node:url";

import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const jiti = createJiti(import.meta.url, { alias: { "@/": `${src}/` } });

const dom = new JSDOM("<!doctype html>", { url: "http://127.0.0.1:4000/" });
const page = dom.window as unknown as Window & Record<string, unknown>;
for (const name of ["window", "document", "localStorage"]) {
  Object.defineProperty(globalThis, name, {
    configurable: true,
    value: name === "window" ? page : page[name],
  });
}

const {
  addBrowserProfile,
  addRecentPage,
  DEFAULT_BROWSER_PREFS,
  parseBrowserPrefs,
  readBrowserPrefs,
  removeRecentPage,
  setBrowserPrefs,
} = await jiti.import<typeof import("./browser-prefs")>("./browser-prefs");

const recent = () => JSON.parse(localStorage.getItem("app.browser.recent") ?? "[]") as string[];

beforeEach(() => {
  delete page.__APP_ENV__;
  document.cookie = "app_browser_prefs=;path=/;max-age=0";
  setBrowserPrefs(DEFAULT_BROWSER_PREFS);
  for (const url of recent()) removeRecentPage(url);
});

test("a broken saved value gives the defaults, and one invalid field leaves the others", () => {
  for (const raw of [null, "", "{", "null", "3", "[]"])
    assert.deepEqual(parseBrowserPrefs(raw), DEFAULT_BROWSER_PREFS, String(raw));
  const bad: Record<string, unknown> = {
    profiles: [{ id: "incognito-2", name: "x" }],
    viewport: "watch",
    zoom: 3,
    appearance: "blue",
    searchEngine: "gone",
    customSearchUrl: "https://%s.example.com/",
    floatingPreview: "yes",
    recordingRate: 24,
    recordKeys: 1,
    recordMouse: null,
  };
  for (const [key, value] of Object.entries(bad)) {
    const other = key === "zoom" ? { recordKeys: true } : { zoom: 1.5 };
    assert.deepEqual(
      parseBrowserPrefs(JSON.stringify({ ...other, [key]: value })),
      { ...DEFAULT_BROWSER_PREFS, ...other },
      key,
    );
  }
});

test("the default profile is never the private one or a deleted one", () => {
  const saved = (defaultProfile: string) =>
    parseBrowserPrefs(JSON.stringify({ profiles: [{ id: "work", name: "Work" }], defaultProfile }))
      .defaultProfile;
  assert.equal(saved("work"), "work");
  assert.equal(saved("incognito"), "default");
  assert.equal(saved("gone"), "default");
  setBrowserPrefs({ profiles: [{ id: "work", name: "Work" }], defaultProfile: "work" });
  setBrowserPrefs({ profiles: [] });
  assert.equal(readBrowserPrefs().defaultProfile, "default");
});

test("only the local app writes the cookie, and only changed values are stored", () => {
  setBrowserPrefs({ zoom: 1.25 });
  assert.equal(document.cookie, "");
  page.__APP_ENV__ = { localMode: true };
  setBrowserPrefs({ zoom: 1.5 });
  assert.deepEqual(JSON.parse(localStorage.getItem("app.prefs.browser")!), { zoom: 1.5 });
  assert.equal(decodeURIComponent(document.cookie), 'app_browser_prefs={"zoom":1.5}');
});

test("choices that do not fit in the store change nothing", () => {
  // Each Hebrew letter takes six characters in a cookie.
  const name = "\u05d0".repeat(48);
  let added = 0;
  while (addBrowserProfile(name)) added += 1;
  assert.ok(added > 5 && added < 24, String(added));
  assert.equal(readBrowserPrefs().profiles.length, added);
  assert.equal(addBrowserProfile("   "), null);
});

test("the recent pages keep the last eight web pages, each one time", () => {
  for (let n = 1; n <= 9; n += 1) addRecentPage(`https://a.test/${n}`);
  addRecentPage("https://a.test/5");
  addRecentPage("file:///etc/hosts");
  assert.deepEqual(
    recent().map((url) => url.at(-1)),
    ["5", "9", "8", "7", "6", "4", "3", "2"],
  );
  removeRecentPage("https://a.test/9");
  assert.equal(recent().length, 7);
});
