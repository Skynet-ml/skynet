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

type Mounted = Awaited<ReturnType<typeof mount>>["live"];
async function start(live: Mounted, id: string) {
  let load = 0;
  await React.act(async () => {
    load = live.hook.startLoad(id);
  });
  return load;
}
async function finish(live: Mounted, load: number) {
  let last = false;
  await React.act(async () => {
    last = live.hook.finishLoad(load);
  });
  return last;
}

test("when two chats load, only the last one opens, whatever order the answers come in", async () => {
  const { live, unmount } = await mount();
  let a = await start(live, "a");
  let b = await start(live, "b");
  assert.equal(await finish(live, b), true);
  assert.equal(await finish(live, a), false);
  assert.equal(live.hook.loadingChat, null);

  a = await start(live, "a");
  b = await start(live, "b");
  assert.equal(await finish(live, a), false);
  assert.equal(live.hook.loadingChat, "b");
  await unmount();
});

test("when one chat loads two times, only its newest load ends the loading", async () => {
  const { live, unmount } = await mount();
  for (const between of [[], ["b"]]) {
    const first = await start(live, "a");
    for (const id of between) await start(live, id);
    const second = await start(live, "a");
    assert.equal(await finish(live, first), false);
    assert.equal(live.hook.loadingChat, "a");
    assert.equal(live.hook.isLoading("a"), true);
    assert.equal(await finish(live, second), true);
    assert.equal(await finish(live, first), false);
    assert.equal(live.hook.isLoading("a"), false);
  }
  await unmount();
});

test("a new chat or the setup drops the load, so its late answer opens nothing", async () => {
  const { live, show, unmount } = await mount();
  const dropped = await start(live, "a");
  await React.act(async () => live.hook.dropLoad());
  assert.equal(await finish(live, dropped), false);

  const hidden = await start(live, "a");
  await show(true);
  assert.equal(live.hook.loadingChat, null);
  assert.equal(await finish(live, hidden), false);
  await unmount();
});
