import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const jiti = createJiti(import.meta.url, { alias: { "@/": `${src}/` } });
const dom = new JSDOM("<!doctype html><p id=root></p>", { url: "http://127.0.0.1:4000/" });
Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  Event: dom.window.Event,
  IS_REACT_ACT_ENVIRONMENT: true,
});
const React = await jiti.import<typeof import("react")>("react");
const { createRoot } = await jiti.import<typeof import("react-dom/client")>("react-dom/client");
const share = await jiti.import<typeof import("./panel-share")>("./panel-share.ts");
const prefs = await jiti.import<typeof import("./device-prefs")>("./device-prefs.ts");
beforeEach(() => dom.window.localStorage.clear());

void test("a broken store is no choice, and old chats make place for new ones", () => {
  dom.window.localStorage.setItem(share.PANEL_SHARE_KEY, "{");
  assert.equal(share.readShares().size, 0);
  dom.window.localStorage.setItem(share.PANEL_SHARE_KEY, '[["a",0.5],["b",7],["c"],3]');
  assert.deepEqual([...share.readShares()], [["a", 0.5]]);
  share.storeShare("*", 0.3);
  for (let i = 0; i < 205; i++) share.storeShare(`chat-${i}`, 0.6);
  assert.equal(share.readShares().size, 201);
  assert.equal(share.readShares().get("*"), 0.3);
  assert.equal(share.readShares().has("chat-4"), false);
});

void test("one width serves every chat, or each chat keeps its own", async () => {
  let seen: ReturnType<typeof share.usePanelShare>;
  const Probe = ({ chat }: { chat: string | null }) => ((seen = share.usePanelShare(chat)), null);
  const root = createRoot(document.getElementById("root")!);
  const show = (chat: string | null) => React.act(async () => root.render(React.createElement(Probe, { chat })));
  await show("one");
  assert.equal(seen![0], share.CHAT_SHARE);
  await React.act(async () => seen![1](0.3));
  await show("two");
  assert.equal(seen![0], 0.3);
  await React.act(async () => prefs.setDevicePrefs({ samePanelWidth: false }));
  await React.act(async () => seen![1](0.6));
  await show("one");
  assert.equal(seen![0], 0.3);
  await show("two");
  assert.equal(seen![0], 0.6);
  await React.act(async () => root.unmount());
});
