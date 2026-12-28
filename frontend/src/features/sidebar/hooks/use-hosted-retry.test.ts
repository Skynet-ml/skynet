import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/hooks/use-linked-account") {
      const stub = "export const onLinkChange = () => () => {};";
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stub)}` };
    }
    if (specifier === "../lib/merge-runs") {
      return { shortCircuit: true, url: new URL("../lib/merge-runs.ts", import.meta.url).href };
    }
    return nextResolve(specifier, context);
  },
});
const { useHostedRetry } = await import("./use-hosted-retry.ts");
const { createRoot } = await import("react-dom/client");

test("the retry gives up only after its last try failed, and an answer clears it", async () => {
  const dom = new JSDOM("<div id='root'></div>");
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  let current: ReturnType<typeof useHostedRetry>;
  function Probe() {
    current = useHostedRetry();
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const load = (failed: boolean) => React.act(async () => current.failed(failed));
  const state = () => [current.pending, current.gaveUp];
  try {
    await React.act(async () => root.render(React.createElement(Probe)));
    assert.deepEqual(state(), [false, false]);
    for (let i = 0; i < 3; i++) {
      await load(true);
      assert.deepEqual(state(), [true, false]);
    }
    await load(true);
    assert.deepEqual(state(), [false, true]);
    await load(false);
    assert.deepEqual(state(), [false, false]);
  } finally {
    await React.act(async () => root.unmount());
    dom.window.close();
  }
});
