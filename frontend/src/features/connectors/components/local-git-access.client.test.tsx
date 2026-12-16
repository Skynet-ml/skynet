/*
 * node --test cannot load .tsx. To run this file by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/settings",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
const testWindow = dom.window as unknown as {
  __APP_MESSAGES__: unknown;
  __APP_ENV__?: { localMode?: true };
};
testWindow.__APP_MESSAGES__ = buildActiveCatalog("en");

let selected: string | null = null;
const methods = { gh: true, credential_helper: false, ssh: true };
const requests: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(String(input), "https://api.example.test");
  const method = init?.method ?? "GET";
  requests.push(`${method} ${url.pathname}`);
  const json = (body: unknown) =>
    new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  if (url.pathname === "/local/git-access" && method === "GET") return json({ methods, selected });
  if (url.pathname === "/local/git-access" && method === "PUT") {
    selected = JSON.parse(String(init?.body)).method;
    return json({ selected });
  }
  if (url.pathname.endsWith("/repos")) return json({ repositories: [] });
  throw new Error(`unexpected request ${method} ${url.pathname}`);
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { LocalGitAccess } = await import("./LocalGitAccess");
const { listGithubRepositories } = await import("@/shared/lib/api");

after(() => dom.window.close());

/** Mount the section and give the container and an unmount step back. */
async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<LocalGitAccess />));
  const unmount = async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
  return { container, unmount };
}

/** The radio button with this text. */
function radio(container: HTMLElement, label: string) {
  const found = [...container.querySelectorAll<HTMLButtonElement>('[role="radio"]')].find((el) =>
    el.textContent?.startsWith(label),
  );
  assert.ok(found, `no radio "${label}"`);
  return found;
}

void test("the web app shows no git method section", async () => {
  delete testWindow.__APP_ENV__;
  requests.length = 0;
  const { container, unmount } = await mount();
  try {
    assert.equal(container.innerHTML, "");
    assert.deepEqual(requests, []);
  } finally {
    await unmount();
  }
});

void test("the Mac app saves the picked git method and the picker then lists with it", async () => {
  testWindow.__APP_ENV__ = { localMode: true };
  selected = null;
  const { container, unmount } = await mount();
  try {
    assert.equal(radio(container, "GitHub connector").getAttribute("aria-checked"), "true");
    assert.equal(radio(container, "Git credential helper").disabled, true);
    assert.match(radio(container, "Git credential helper").textContent!, /Not set up on this Mac/);

    await React.act(async () => radio(container, "SSH key").click());
    assert.equal(selected, "ssh");
    assert.equal(radio(container, "SSH key").getAttribute("aria-checked"), "true");

    requests.length = 0;
    await listGithubRepositories("", "github");
    await listGithubRepositories("", "gitlab");
    assert.deepEqual(requests, ["GET /local/git-access/repos", "GET /connectors/gitlab/repos"]);

    await React.act(async () => radio(container, "GitHub connector").click());
    assert.equal(selected, null);
    requests.length = 0;
    await listGithubRepositories("", "github");
    assert.deepEqual(requests, ["GET /connectors/github/repos"]);
  } finally {
    await unmount();
  }
});
