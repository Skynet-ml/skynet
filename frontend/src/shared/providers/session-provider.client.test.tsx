/*
 * A failed session check keeps the app open; only the server's "signed out"
 * closes it. session-provider.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/chat?c=1#last",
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
  CustomEvent: dom.window.CustomEvent,
  // An open channel would keep the test process alive.
  BroadcastChannel: undefined,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const { createRoot } = await import("react-dom/client");
const { __NEXTAUTH, useSession } = await import("next-auth/react");
const { SessionProvider } = await import("./session-provider");
const { askSession } = await import("@/shared/lib/ask-session");

const SESSION = {
  user: { email: "user@example.test", name: "User" },
  expires: "2099-01-01T00:00:00.000Z",
};
type Answer = "down" | "error" | "signed_out" | "signed_in";
let answer: Answer = "signed_in";
let checks = 0;
globalThis.fetch = async () => {
  checks += 1;
  if (answer === "down") throw new TypeError("fetch failed");
  if (answer === "error") return Response.json({ message: "bad" }, { status: 503 });
  return Response.json(answer === "signed_in" ? SESSION : null);
};

let mounts = 0;
/** Closes on a lost session, as AppShell does. */
function App() {
  const { status } = useSession();
  return status === "authenticated" ? <Form /> : null;
}
function Form() {
  React.useEffect(() => void (mounts += 1), []);
  return <input defaultValue="" />;
}

let close = () => {};
async function open(session: typeof SESSION | null) {
  mounts = 0;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  close = () => {
    React.act(() => root.unmount());
    container.remove();
  };
  await React.act(async () =>
    root.render(
      <SessionProvider session={session as never}>
        <App />
      </SessionProvider>,
    ),
  );
  return container;
}
const wait = (ms: number) =>
  React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, ms))));
// "poll" is the 5-minute check, "storage" the message of another window.
const read = async (event: "poll" | "storage") => {
  __NEXTAUTH._lastSync = 0;
  await React.act(async () => void (await __NEXTAUTH._getSession({ event })));
};

afterEach(() => close());
after(() => dom.window.close());

for (const failure of ["down", "error"] as const) {
  void test(`a poll that fails (${failure}) keeps the typed text, and the session comes back`, async () => {
    answer = "signed_in";
    const container = await open(SESSION);
    container.querySelector("input")!.value = "half a sentence";
    answer = failure;
    await read("poll");
    await wait(700);
    assert.equal(container.querySelector("input")?.value, "half a sentence");
    answer = "signed_in";
    await wait(1200);
    assert.equal(container.querySelector("input")?.value, "half a sentence");
    assert.equal(mounts, 1);
    // The poll of NextAuth runs only while it holds a session.
    assert.ok(__NEXTAUTH._session);
    const settled = checks;
    await wait(1200);
    assert.equal(checks, settled);
  });
}

void test("a sign-out in another window closes the app", async () => {
  answer = "signed_in";
  const container = await open(SESSION);
  answer = "signed_out";
  await read("storage");
  await wait(20);
  assert.equal(container.querySelector("input"), null);
});

void test("a sign-out that a server error hides closes the app at the next answer", async () => {
  answer = "signed_in";
  const container = await open(SESSION);
  answer = "error";
  await read("storage");
  await wait(20);
  assert.ok(container.querySelector("input"));
  answer = "signed_out";
  await wait(700);
  assert.equal(container.querySelector("input"), null);
});

void test("a page that never had a session stays closed while the server fails", async () => {
  answer = "error";
  const container = await open(null);
  await wait(20);
  assert.equal(container.querySelector("input"), null);
});

void test("the check goes on while a sign-out that can still fail runs", async () => {
  answer = "signed_out";
  let ending = true;
  let left = 0;
  const stop = askSession(() => {
    if (ending) return false;
    left += 1;
    return true;
  });
  await wait(100);
  ending = false;
  await wait(700);
  stop();
  assert.equal(left, 1);
});
