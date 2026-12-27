import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const stubs: Record<string, string> = {
  "../lib/tool-meta":
    "export const toolInText = (name, _marked, known) => known.get(name) ?? null;",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return {
        shortCircuit: true,
        url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}`,
      };
    }
    return nextResolve(specifier === "../lib/known-tools" ? `${specifier}.ts` : specifier, context);
  },
});

const { useToolNames } = await import("./use-tool-names.ts");
const { noteTools } = await import("../lib/known-tools.ts");
const { createRoot } = await import("react-dom/client");

type Messages = { content?: string; toolCalls?: { tool: string }[] }[];
type Props = { messages?: Messages; chatId?: string | null };

test("each panel draws only its own chat's tools and gets a new lookup only for a new tool", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const shown: Record<string, ReturnType<typeof useToolNames>> = {};
  function Panel({ name, messages, chatId }: Props & { name: string }) {
    shown[name] = useToolNames(messages, chatId);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const render = (panels: Record<string, Props>) =>
    React.act(async () =>
      root.render(
        Object.entries(panels).map(([name, props]) =>
          React.createElement(Panel, { key: name, name, ...props }),
        ),
      ),
    );
  const names = (panel: string) =>
    ["offered_a", "offered_b", "called_a", "docs_call"].filter((name) => shown[panel]!(name, true));
  const call = { toolCalls: [{ tool: "called_a" }] };
  const docs = [{ toolCalls: [{ tool: "docs_call" }] }];

  // A chat in two panels, another chat, a docs answer with no id, and a chat still loading.
  await render({
    a1: { messages: [call], chatId: "a" },
    a2: { messages: [call], chatId: "a" },
    b: { messages: [], chatId: "b" },
    docs: { messages: docs },
    loading: {},
  });
  // An old chat has no noted tools, but its stored calls still show.
  assert.deepEqual(names("a1"), ["called_a"]);
  const before = { ...shown };
  await React.act(async () => {
    noteTools("a", ["offered_a"]);
  });
  assert.deepEqual(
    [names("a1"), names("a2")],
    [
      ["offered_a", "called_a"],
      ["offered_a", "called_a"],
    ],
  );
  assert.deepEqual([names("b"), names("docs"), names("loading")], [[], ["docs_call"], []]);
  assert.equal(shown.b, before.b);
  assert.equal(shown.docs, before.docs);

  // Streamed text replaces the messages, and a repeated call adds no tool.
  const lookup = shown.a1;
  await render({ a1: { messages: [call, { content: "more" }, call], chatId: "a" } });
  assert.equal(shown.a1, lookup);
  // One panel moves to another chat.
  noteTools("b", ["offered_b"]);
  await render({ a1: { messages: [], chatId: "b" } });
  assert.deepEqual(names("a1"), ["offered_b"]);
  // A chat with no id yet has only its own calls.
  await render({ a1: { messages: [call], chatId: null } });
  assert.deepEqual(names("a1"), ["called_a"]);
  await React.act(async () => root.unmount());
});
