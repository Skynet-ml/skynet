import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const { useSeenOnLeave } = await import("./use-seen-on-leave.ts");
const { createRoot } = await import("react-dom/client");

interface Props {
  id: string | null;
  busy: boolean;
  shown: boolean;
}

test("the chat on view is marked seen when its turn ends, on a switch, and when it hides", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const seen: string[] = [];
  const markSeen = (id: string) => seen.push(id);
  function Probe({ id, busy, shown }: Props) {
    useSeenOnLeave(id, busy, shown, markSeen);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (props: Props) => React.act(async () => root.render(React.createElement(Probe, props)));
  try {
    // A new chat gets its id while its first turn runs: no mark yet.
    await show({ id: null, busy: true, shown: true });
    await show({ id: "a", busy: true, shown: true });
    assert.deepEqual(seen, []);
    await show({ id: "a", busy: false, shown: true });
    assert.deepEqual(seen, ["a"]);
    await show({ id: "b", busy: false, shown: true });
    assert.deepEqual(seen, ["a", "a"]);
    await show({ id: "b", busy: false, shown: false });
    assert.deepEqual(seen, ["a", "a", "b"]);
  } finally {
    await React.act(async () => root.unmount());
  }
});
