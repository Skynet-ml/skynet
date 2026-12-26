import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const { useLoadingChat } = await import("./use-loading-chat.ts");
const { createRoot } = await import("react-dom/client");

async function mount() {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const live = {} as { hook: ReturnType<typeof useLoadingChat> };
  function Panel({ inSetup }: { inSetup: boolean }) {
    const hook = useLoadingChat(inSetup);
    React.useLayoutEffect(() => {
      live.hook = hook;
    });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (inSetup = false) =>
    React.act(async () => root.render(React.createElement(Panel, { inSetup })));
  await show();
  return { live, show, unmount: () => React.act(async () => root.unmount()) };
}

test("when two chats load, only the last one opens, whatever order the answers come in", async () => {
  const { live, unmount } = await mount();
  await React.act(async () => live.hook.startLoad("a"));
  await React.act(async () => live.hook.startLoad("b"));
  let opened: string[] = [];
  await React.act(async () => {
    opened = ["b", "a"].filter((id) => live.hook.finishLoad(id));
  });
  assert.deepEqual(opened, ["b"]);
  assert.equal(live.hook.loadingChat, null);

  await React.act(async () => live.hook.startLoad("a"));
  await React.act(async () => live.hook.startLoad("b"));
  await React.act(async () => {
    assert.equal(live.hook.finishLoad("a"), false);
  });
  assert.equal(live.hook.loadingChat, "b");
  await unmount();
});

test("a new chat or the setup drops the load, so its late answer opens nothing", async () => {
  const { live, show, unmount } = await mount();
  await React.act(async () => live.hook.startLoad("a"));
  await React.act(async () => live.hook.dropLoad());
  assert.equal(live.hook.finishLoad("a"), false);

  await React.act(async () => live.hook.startLoad("a"));
  await show(true);
  assert.equal(live.hook.loadingChat, null);
  assert.equal(live.hook.finishLoad("a"), false);
  await unmount();
});
