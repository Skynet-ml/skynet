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
const { AgentThread, CHAT_COLUMN } = await import("./agent-thread");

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

  void it("lines a chat's messages up with the composer box, with room for the scrollbar", () => {
    const { scroll, inner, classes } = thread(
      <AgentThread column>
        <p data-message />
      </AgentThread>,
    );
    // The sides sit on the inner box and are measured from the thread, not the scroll box.
    assert.ok(classes(scroll.parentElement!).includes("@container"));
    assert.ok(!classes(scroll).some((c) => /^(px|ps|pe)-/.test(c)), scroll.className);
    const side = (prefix: string) =>
      classes(inner)
        .find((c) => c.startsWith(`${prefix}[--chat-side:`))
        ?.match(/max\((.+)rem,\(100cqw-var\(--chat-width,48rem\)\)\/2\)/)?.[1];
    const gutter = (prefix: string) =>
      Number(
        CHAT_COLUMN.split(" ")
          .find((c) => c.startsWith(`${prefix}px-`))
          ?.slice(`${prefix}px-`.length),
      ) / 4;
    assert.equal(Number(side("")), gutter(""));
    assert.equal(Number(side("md:")), gutter("md:"));
    // Both cap the content at the same width, so the column's cap is that plus its own gutters.
    for (const prefix of ["", "md:"])
      assert.ok(
        CHAT_COLUMN.split(" ").includes(`${prefix}max-w-[calc(var(--chat-width,48rem)+${gutter(prefix) * 2}rem)]`),
        CHAT_COLUMN,
      );
    // Wide content scrolls in its own box, never the whole column.
    assert.ok(classes(scroll).includes("overflow-x-hidden"), scroll.className);
    assert.ok(classes(inner).includes("ps-(--chat-side)"), inner.className);
    assert.ok(
      classes(inner).includes("pe-[calc(var(--chat-side)-(100cqw-100%))]"),
      inner.className,
    );
  });

  void it("keeps the full width in a thread without a column", () => {
    const { scroll, inner, classes } = thread(
      <AgentThread>
        <p data-message />
      </AgentThread>,
    );
    assert.ok(classes(scroll).includes("px-4"), scroll.className);
    assert.ok(!inner.className.includes("--chat-side"), inner.className);
  });
});
