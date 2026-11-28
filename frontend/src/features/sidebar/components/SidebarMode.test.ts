import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import path from "node:path";
import { test } from "node:test";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

// The component graph pulls in stylesheets that Node cannot load.
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});
// Modules that render JSX at load time read the global React.
(globalThis as { React?: typeof React }).React = React;
const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});

const { deleteChat } = await jiti.import<{
  deleteChat: (id: string, remove: (id: string) => Promise<boolean>) => Promise<boolean>;
}>("./SidebarMode");
const { CONVERSATION_DELETED_EVENT } = await jiti.import<{ CONVERSATION_DELETED_EVENT: string }>(
  "@/features/agent-panel",
);

test("the panel hears of a delete only after the server deleted the chat", async () => {
  const dom = new JSDOM("", { url: "https://desktop.test" });
  Object.assign(globalThis, { window: dom.window, CustomEvent: dom.window.CustomEvent });
  const heard: string[] = [];
  window.addEventListener(CONVERSATION_DELETED_EVENT, (e) => heard.push((e as CustomEvent<string>).detail));
  const order: string[] = [];

  assert.equal(await deleteChat("kept", async () => false), false);
  assert.deepEqual(heard, []);

  const gone = await deleteChat("gone", async (id) => {
    order.push(`remove:${id}`);
    assert.deepEqual(heard, []);
    return true;
  });
  assert.equal(gone, true);
  assert.deepEqual(order, ["remove:gone"]);
  assert.deepEqual(heard, ["gone"]);
});
