/*
 * node --test cannot load .tsx, so this runs through jiti (agent-thread.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { JSDOM } from "jsdom";

import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import { setServerMessages } from "@/shared/lib/runtime-messages";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { AgentThread } = await import("./agent-thread");

setServerMessages(buildActiveCatalog("en"), "en");
setClientLocale("en");

/** Render a thread and return its scroll box and the box inside it. */
function thread(node: React.ReactElement) {
  const doc = new JSDOM(renderToStaticMarkup(node)).window.document;
  const scroll = doc.querySelector(".overflow-y-auto")!;
  assert.ok(scroll, "the thread has a scroll box");
  const inner = scroll.firstElementChild!;
  return { scroll, inner, classes: (el: Element) => el.className.split(/\s+/) };
}

void describe("AgentThread", () => {
  void it("puts the vertical padding inside the scroll box, so sticky code headers reach its top", () => {
    const { scroll, inner, classes } = thread(
      <AgentThread>
        <p data-message />
      </AgentThread>,
    );
    assert.ok(!classes(scroll).some((c) => /^(py|pt|pb)-/.test(c)), scroll.className);
    assert.ok(classes(inner).includes("py-4"), inner.className);
    assert.ok(inner.querySelector("[data-message]"), "the messages sit in the inner box");
    assert.ok(!classes(inner).includes("h-full"), "a chat with messages grows with them");
  });

  void it("lets the empty state fill the thread's height", () => {
    const { inner, classes } = thread(
      <AgentThread isEmpty emptyState={<div data-empty />}>
        {null}
      </AgentThread>,
    );
    assert.ok(classes(inner).includes("h-full"), inner.className);
    assert.ok(inner.querySelector("[data-empty]"));
  });
});
