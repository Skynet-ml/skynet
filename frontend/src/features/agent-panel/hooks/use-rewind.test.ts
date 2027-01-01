/** The rewind dialog of a local engine chat: it asks again when the files changed, and the turns stay until then. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const stubs: Record<string, string> = {
  "react-toastify":
    "const add = (k) => globalThis.rewindTest.toasts.push(k); export const toast = { error: add, warning: add };",
  "@/shared/lib/messages": "export const msg = (k) => k;",
  "./return-message": "export const returnMessage = () => {};",
  "../lib/conversation-api": `
    export const previewRewind = async () => globalThis.rewindTest.previews.shift();
    export const rewindConversation = async (...args) => {
      globalThis.rewindTest.sent.push(args);
      return globalThis.rewindTest.results.shift();
    };`,
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    const stub = stubs[specifier];
    return stub
      ? { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stub)}` }
      : nextResolve(specifier, context);
  },
});
const { useRewind } = await import("./use-rewind.ts");
const { createRoot } = await import("react-dom/client");

const plan = (fingerprint: string, otherEdits: string[] = []) => ({
  checkpointId: "cp0",
  fingerprint,
  files: [{ path: "a.ts", kind: "changed" as const }],
  total: 1,
  otherEdits,
});

test("a rewind that must look again shows the new files, and only the next yes goes with them", async () => {
  const dom = new JSDOM("<div id='root'></div>");
  const first = plan("one");
  const second = plan("two", ["mine.ts"]);
  const world = {
    previews: [first, second].map((each) => ({ conversation: true, files: true, plan: each })),
    results: ["look_again", "files_left"],
    sent: [] as unknown[][],
    toasts: [] as string[],
  };
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
    rewindTest: world,
  });
  const cuts: number[] = [];
  const args = {
    agent: {
      conversationId: "c",
      sessionKey: "s",
      messages: [
        { role: "user", content: "one" },
        { role: "assistant", content: "re one" },
      ],
      cutMessages: (_ask: unknown, index: number) => void cuts.push(index),
    },
    busy: false,
    drafts: { draftId: "d", hasDraft: () => true },
  } as unknown as Parameters<typeof useRewind>[0];
  let hook!: ReturnType<typeof useRewind>;
  function Probe() {
    hook = useRewind(args);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const settle = (act: () => void) =>
    React.act(async () => {
      act();
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
  await settle(() => root.render(React.createElement(Probe)));

  await settle(() => void hook.rewind(0));
  assert.deepEqual([hook.dialog.open, hook.dialog.plan, hook.dialog.again], [true, first, undefined]);

  await settle(() => hook.dialog.onConfirm(true));
  assert.deepEqual([hook.dialog.open, hook.dialog.plan, hook.dialog.again], [true, second, true]);
  assert.deepEqual(cuts, []);

  await settle(() => hook.dialog.onConfirm(true));
  assert.equal(hook.dialog.open, false);
  assert.deepEqual(world.sent, [
    ["c", 0, true, first],
    ["c", 0, true, second],
  ]);
  // The chat went back, so the turns leave; the user hears that the files did not.
  assert.deepEqual(cuts, [0]);
  assert.deepEqual(world.toasts, ["local_engine.rewind.files_left"]);
  await React.act(async () => root.unmount());
});
