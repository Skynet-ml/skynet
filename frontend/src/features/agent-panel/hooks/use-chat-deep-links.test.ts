import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const { newChatHref, useChatDeepLinks } = await import("./use-chat-deep-links.ts");
const { createRoot } = await import("react-dom/client");

interface Probe {
  pathname: string;
  search: string;
  inSetup?: boolean;
  /** The panel gives a new `onNew`, so the effect runs again. */
  freshNew?: boolean;
}

async function mount() {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const calls: string[] = [];
  const onOpen = (id: string) => calls.push(`open:${id}`);
  const onNew = (workspace: { repository: string | null; path: string | null } | null) =>
    calls.push(workspace ? `new:${workspace.repository ?? workspace.path}` : "new");
  const replace = (href: string) => calls.push(`replace:${href}`);
  function Links({ pathname, search, inSetup = false, freshNew = false }: Probe) {
    useChatDeepLinks({
      pathname,
      searchParams: new URLSearchParams(search),
      inSetup,
      onOpen,
      onNew: freshNew ? (workspace) => onNew(workspace) : onNew,
      replace,
    });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (probe: Probe) =>
    React.act(async () => root.render(React.createElement(Links, probe)));
  return { calls, show, unmount: () => React.act(async () => root.unmount()) };
}

test("a ?new=1 or ?chat= link on another page is not a chat link", async () => {
  const { calls, show, unmount } = await mount();
  try {
    await show({ pathname: "/datasets", search: "new=1" });
    await show({ pathname: "/storage", search: "chat=c1" });
    assert.deepEqual(calls, []);
  } finally {
    await unmount();
  }
});

test("on /chat, ?new=1 opens a blank chat and ?chat= opens that chat, then the link goes", async () => {
  const { calls, show, unmount } = await mount();
  try {
    await show({ pathname: "/chat", search: "new=1" });
    await show({ pathname: "/chat", search: "" });
    await show({ pathname: "/chat", search: "chat=c1" });
    assert.deepEqual(calls, ["new", "replace:/chat", "open:c1", "replace:/chat"]);
  } finally {
    await unmount();
  }
});

test("a second effect run on the same ?new=1 link opens no second blank chat", async () => {
  const { calls, show, unmount } = await mount();
  try {
    await show({ pathname: "/chat", search: "new=1", freshNew: true });
    await show({ pathname: "/chat", search: "new=1", freshNew: true });
    assert.deepEqual(calls, ["new", "replace:/chat"]);
    // The link is gone, so the next one counts.
    await show({ pathname: "/chat", search: "", freshNew: true });
    await show({ pathname: "/chat", search: "new=1", freshNew: true });
    assert.deepEqual(calls, ["new", "replace:/chat", "new", "replace:/chat"]);
  } finally {
    await unmount();
  }
});

test("a chat link waits while the setup is open, and the same chat can open twice", async () => {
  const { calls, show, unmount } = await mount();
  try {
    await show({ pathname: "/chat", search: "chat=c1", inSetup: true });
    assert.deepEqual(calls, []);
    await show({ pathname: "/chat", search: "chat=c1" });
    // A render while the URL still holds the link does not open it again.
    await show({ pathname: "/chat", search: "chat=c1" });
    await show({ pathname: "/chat", search: "" });
    await show({ pathname: "/chat", search: "chat=c1" });
    assert.deepEqual(calls, ["open:c1", "replace:/chat", "open:c1", "replace:/chat"]);
  } finally {
    await unmount();
  }
});

test("a project's + link opens a blank chat bound to that project; a bad project opens a plain one", async () => {
  const { calls, show, unmount } = await mount();
  try {
    const repo = newChatHref({
      provider: "github",
      repository: "acme/ranker",
      path: null,
      branch: "dev",
    });
    const folder = newChatHref({ provider: "local", repository: null, path: "/Users/me/ranker" });
    assert.equal(newChatHref(null), "/chat?new=1");
    await show({ pathname: "/chat", search: repo.split("?")[1] });
    await show({ pathname: "/chat", search: "" });
    await show({ pathname: "/chat", search: folder.split("?")[1] });
    await show({ pathname: "/chat", search: "" });
    await show({ pathname: "/chat", search: "new=1&project=%7Bbroken" });
    assert.deepEqual(calls, [
      "new:acme/ranker",
      "replace:/chat",
      "new:/Users/me/ranker",
      "replace:/chat",
      "new",
      "replace:/chat",
    ]);
  } finally {
    await unmount();
  }
});
