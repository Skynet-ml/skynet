import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const { useChatDeepLinks } = await import("./use-chat-deep-links.ts");
const { createRoot } = await import("react-dom/client");

interface Probe {
  pathname: string;
  search: string;
  inSetup?: boolean;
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
  const onNew = () => calls.push("new");
  const replace = (href: string) => calls.push(`replace:${href}`);
  function Links({ pathname, search, inSetup = false }: Probe) {
    useChatDeepLinks({
      pathname,
      searchParams: new URLSearchParams(search),
      inSetup,
      onOpen,
      onNew,
      replace,
    });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (probe: Probe) => React.act(async () => root.render(React.createElement(Links, probe)));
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
