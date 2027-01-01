/*
 * Mounts the session gate in jsdom against a fake session endpoint.
 * session-gate.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { __NEXTAUTH } from "next-auth/react";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><body><div id='root'></div></body>", {
  url: "https://example.test/",
});
const opened: string[] = [];
const location = {
  pathname: "/optimizations/7",
  search: "?tab=log",
  hash: "#step-3",
  replace: (url: string) => void opened.push(url),
};
Object.assign(dom.window, { __APP_MESSAGES__: buildActiveCatalog("en") });
Object.assign(globalThis, {
  React,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  IS_REACT_ACT_ENVIRONMENT: true,
  // jsdom does not let a test replace `location`.
  window: new Proxy(dom.window, {
    get: (target, key) => (key === "location" ? location : Reflect.get(target, key)),
  }),
});

const { createRoot } = await import("react-dom/client");
const { SessionGate } = await import("./session-gate");
const { takeKeptHash } = await import("@/shared/lib/kept-hash");

/** Mount the gate, answer its checks in order, and return what NextAuth was told to do. */
async function gate(answers: Array<() => Response>, until: () => boolean) {
  const events: unknown[] = [];
  opened.length = 0;
  __NEXTAUTH._getSession = async (options?: unknown) => void events.push(options);
  let checks = 0;
  globalThis.fetch = async () => answers[Math.min(checks++, answers.length - 1)]!();
  const root = createRoot(document.getElementById("root")!);
  await React.act(async () => root.render(<SessionGate />));
  const end = Date.now() + 5_000;
  while (!until() && events.length === 0 && Date.now() < end)
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
  await React.act(async () => root.unmount());
  return { events, checks };
}

const refused = () => Response.json({ error: "down" }, { status: 503 });

void test("a failed session check keeps the visitor here and restores the session when the server answers", async () => {
  const signedIn = () => Response.json({ user: { name: "Dev" } });
  const { events, checks } = await gate([refused, signedIn], () => opened.length > 0);
  assert.deepEqual(opened, [], "a server error is not a sign-out");
  assert.deepEqual(events, [{ event: "storage" }]);
  assert.equal(checks, 2);
});

void test("a visitor with no session goes to the login page, and comes back to the same page", async () => {
  const { events } = await gate([() => Response.json({})], () => opened.length > 0);
  assert.deepEqual(opened, ["/login?callbackUrl=%2Foptimizations%2F7%3Ftab%3Dlog%23step-3"]);
  assert.deepEqual(events, []);
});

void test("the text of a prompt link stays in this tab and never goes into the login address", async () => {
  const page = { ...location };
  Object.assign(location, { pathname: "/new", search: "", hash: "#prompt=secret%20plan" });
  try {
    await gate([() => Response.json({})], () => opened.length > 0);
  } finally {
    Object.assign(location, page);
  }
  assert.deepEqual(opened, ["/login?callbackUrl=%2Fnew"]);
  assert.equal(takeKeptHash(), "#prompt=secret%20plan");
  assert.equal(takeKeptHash(), "", "the text comes back only once");
});
