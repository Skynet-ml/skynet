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
  alias: {
    // The bundled packages of scripts/test-preload.cjs.
    ...JSON.parse(process.env.SKYNET_TEST_ALIASES ?? "{}"),
    "@/": `${path.join(process.cwd(), "src")}/`,
  },
});

const { deleteChat } = await jiti.import<{
  deleteChat: (id: string, remove: (id: string) => Promise<boolean>) => Promise<boolean>;
}>("./SidebarMode");
const { CONVERSATION_DELETED_EVENT } = await jiti.import<{ CONVERSATION_DELETED_EVENT: string }>(
  "@/features/agent-panel",
);

test("the panel stops the chat's stream before the delete request goes out", async () => {
  const dom = new JSDOM("", { url: "https://desktop.test" });
  Object.assign(globalThis, { window: dom.window, CustomEvent: dom.window.CustomEvent });
  const order: string[] = [];
  window.addEventListener(CONVERSATION_DELETED_EVENT, (e) =>
    order.push(`abort:${(e as CustomEvent<string>).detail}`),
  );

  const gone = await deleteChat("gone", async (id) => {
    order.push(`delete:${id}`);
    return true;
  });
  assert.equal(gone, true);
  assert.deepEqual(order, ["abort:gone", "delete:gone"]);

  assert.equal(await deleteChat("kept", async () => false), false);
});
