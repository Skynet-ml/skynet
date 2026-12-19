import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const { SIDEBAR_MODE_STORAGE_KEY, useSidebarMode } = await import("./use-sidebar-mode.ts");
const { createRoot } = await import("react-dom/client");

type Mode = ReturnType<typeof useSidebarMode>;

async function mount(chatsEnabled: boolean, saved?: string, seen: Array<Mode[0]> = []) {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    MutationObserver: dom.window.MutationObserver,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  if (saved) window.localStorage.setItem(SIDEBAR_MODE_STORAGE_KEY, saved);
  const state: { current?: Mode } = {};
  function Probe() {
    state.current = useSidebarMode(chatsEnabled);
    seen.push(state.current[0]);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  await React.act(async () => root.render(React.createElement(Probe)));
  return { state, unmount: () => React.act(async () => root.unmount()) };
}

test("the sidebar opens on Chats, and a pick persists", async () => {
  const { state, unmount } = await mount(true);
  try {
    assert.equal(state.current![0], "chats");
    await React.act(async () => state.current![1]("optimizations"));
    assert.equal(state.current![0], "optimizations");
    assert.equal(window.localStorage.getItem(SIDEBAR_MODE_STORAGE_KEY), "optimizations");
  } finally {
    await unmount();
  }
});

test("a saved Optimizations choice comes back on the first render, with no Chats frame", async () => {
  const seen: Array<Mode[0]> = [];
  const { state, unmount } = await mount(true, "optimizations", seen);
  try {
    assert.equal(state.current![0], "optimizations");
    assert.deepEqual([...new Set(seen)], ["optimizations"]);
  } finally {
    await unmount();
  }
});

test("the setup tour shows Optimizations and keeps the saved choice", async () => {
  const { state, unmount } = await mount(true);
  try {
    await React.act(async () => {
      document.documentElement.setAttribute("data-setup-tour", "");
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(state.current![0], "optimizations");
    await React.act(async () => {
      document.documentElement.removeAttribute("data-setup-tour");
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(state.current![0], "chats");
    assert.equal(window.localStorage.getItem(SIDEBAR_MODE_STORAGE_KEY), null);
  } finally {
    await unmount();
  }
});

test("the setup tour's chats stop shows Chats over a saved Optimizations choice", async () => {
  const { state, unmount } = await mount(true, "optimizations");
  try {
    await React.act(async () => {
      document.documentElement.setAttribute("data-setup-tour", "chats");
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(state.current![0], "chats");
    await React.act(async () => {
      document.documentElement.removeAttribute("data-setup-tour");
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(state.current![0], "optimizations");
    assert.equal(window.localStorage.getItem(SIDEBAR_MODE_STORAGE_KEY), "optimizations");
  } finally {
    await unmount();
  }
});

test("with the agent off the mode is Optimizations, also with a saved Chats choice", async () => {
  const { state, unmount } = await mount(false, "chats");
  try {
    assert.equal(state.current![0], "optimizations");
    await React.act(async () => state.current![1]("chats"));
    assert.equal(state.current![0], "optimizations");
  } finally {
    await unmount();
  }
});

test("the server render knows no mode, so no view loads its list", async () => {
  const { renderToString } = await import("react-dom/server");
  const seen: Array<Mode[0]> = [];
  function Probe() {
    seen.push(useSidebarMode(true)[0]);
    return null;
  }
  renderToString(React.createElement(Probe));
  assert.deepEqual(seen, [null]);
});
