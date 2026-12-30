/*
 * Opens a shared link in jsdom while the server is slow.
 * shared-link.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><body><div id='root'></div></body>", {
  url: "https://example.test/",
});
Object.assign(dom.window, { __APP_MESSAGES__: buildActiveCatalog("en") });
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
});
dom.window.matchMedia = globalThis.matchMedia;

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { PathParamsContext, SearchParamsContext } = await import(
  "next/dist/shared/lib/hooks-client-context.shared-runtime"
);
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const pages = {
  run: (await import("./[token]/page")).default,
  artifact: (await import("../artifacts/share/[token]/page")).default,
  dataset: (await import("../datasets/share/[token]/page")).default,
};

const session = {
  user: { email: "user@example.test" },
  expires: "2099-01-01T00:00:00.000Z",
  backendAccessToken: "token",
} as never;

for (const [kind, Page] of Object.entries(pages)) {
  void test(`a slow shared ${kind} link shows its progress, and only a link that opens teaches its time`, async (t) => {
    dom.window.localStorage.clear();
    resetLayoutHintsForTests();
    let now = 0;
    t.mock.timers.enable({ apis: ["setInterval"] });
    t.mock.method(performance, "now", () => now);
    const before = expectedWait("share-claim");
    const opened: string[] = [];
    const router = { replace: (url: string) => void opened.push(url) } as never;
    const host = document.getElementById("root")!;
    const progress = () => host.querySelectorAll('[role="progressbar"]').length;
    const open = async (ms: number, status: number) => {
      let answer = () => {};
      globalThis.fetch = () =>
        new Promise((resolve) => {
          answer = () =>
            resolve(Response.json({ optimization_id: "r1", dataset_id: "d1" }, { status }));
        });
      const root = createRoot(host);
      await React.act(async () =>
        root.render(
          <SessionProvider session={session} refetchOnWindowFocus={false}>
            <AppRouterContext.Provider value={router}>
              <PathParamsContext.Provider value={{ token: "tok" }}>
                <SearchParamsContext.Provider value={new URLSearchParams()}>
                  <Page />
                </SearchParamsContext.Provider>
              </PathParamsContext.Provider>
            </AppRouterContext.Provider>
          </SessionProvider>,
        ),
      );
      assert.equal(progress(), 0);
      await React.act(async () => {
        now += ms;
        t.mock.timers.tick(ms);
      });
      assert.equal(progress(), 1);
      await React.act(async () => {
        answer();
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
      await React.act(async () => root.unmount());
    };
    await open(9000, 404);
    assert.deepEqual(opened, []);
    assert.equal(expectedWait("share-claim"), before, "a dead link");
    await open(6000, 200);
    assert.equal(opened.length, 1);
    assert.equal(expectedWait("share-claim"), 6000);
  });
}
