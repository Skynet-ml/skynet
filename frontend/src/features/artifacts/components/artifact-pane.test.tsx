/*
 * node --test cannot load .tsx, so this runs through jiti (artifact-pane.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, it } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";
import { renderToStaticMarkup } from "react-dom/server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
});
// The classic JSX transform the test loader applies reads a global React.
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  CustomEvent: dom.window.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The pane's artifact read never answers, so the tab stays in its loading state.
  fetch: () => new Promise<Response>(() => {}),
});
after(() => dom.window.close());
const { createRoot } = await import("react-dom/client");
const { CHANGES_TAB, EMPTY_PANE, openArtifact, paneReducer } = await import(
  "../hooks/use-artifacts"
);
const { PaneHost } = await import("./PaneHost");
const CHANGES_TEXT = "changes-pane";
const { ArtifactCard } = await import("../../agent-panel/components/ArtifactCard");

void it("an open adds a tab and selects it; a second open of it keeps one tab", () => {
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1", title: "Plan", kind: "markdown" });
  assert.deepEqual(state.tabs.map((t) => t.key), ["a1"]);
  assert.equal(state.selected, "a1");
  state = paneReducer(state, { type: "select", key: CHANGES_TAB });
  state = paneReducer(state, { type: "open", id: "a1", version: 2 });
  assert.equal(state.tabs.length, 1);
  assert.equal(state.tabs[0]?.version, 2);
  assert.equal(state.tabs[0]?.title, "Plan");
  assert.equal(state.selected, "a1");
});

void it("a draft opens a tab that the finished call's open takes over in place", () => {
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1" });
  state = paneReducer(state, {
    type: "draft",
    draft: { callId: "c1", artifactId: null, title: "New", kind: "html", content: "<p>" },
  });
  assert.deepEqual(state.tabs.map((t) => t.key), ["a1", "draft:c1"]);
  assert.equal(state.selected, "draft:c1");
  state = paneReducer(state, { type: "select", key: "a1" });
  // A later chunk of the same draft does not take the user back.
  state = paneReducer(state, {
    type: "draft",
    draft: { callId: "c1", artifactId: null, title: "New", kind: "html", content: "<p>Hi" },
  });
  assert.equal(state.selected, "a1");
  state = paneReducer(state, { type: "open", id: "a2", callId: "c1" });
  assert.deepEqual(state.tabs.map((t) => t.key), ["a1", "a2"]);
  assert.equal(state.tabs[1]?.draft, null);
  assert.equal(state.tabs[1]?.title, "New");
});

void it("closing the selected tab selects its neighbor, then Changes", () => {
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1" });
  state = paneReducer(state, { type: "open", id: "a2" });
  state = paneReducer(state, { type: "close", key: "a2" });
  assert.equal(state.selected, "a1");
  state = paneReducer(state, { type: "close", key: "a1" });
  assert.deepEqual(state, { tabs: [], selected: CHANGES_TAB });
  assert.equal(paneReducer(state, { type: "select", key: "gone" }), state);
});

void it("with no artifact open the host shows the Changes pane alone, with no tab row", () => {
  const html = renderToStaticMarkup(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  assert.match(html, /changes-pane/);
  assert.doesNotMatch(html, /role="tablist"/);
});

void it("an open event adds a selected tab and shows the pane; close keeps the artifact", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  let opened = 0;
  await act(async () => {
    root.render(<PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => opened++} />);
  });
  await act(async () => {
    openArtifact({ id: "a1", title: "Plan", kind: "markdown" });
  });
  assert.equal(opened, 1);
  const tabs = [...host.querySelectorAll('[role="tab"]')];
  assert.deepEqual(
    tabs.map((t) => t.getAttribute("aria-selected")),
    ["false", "true"],
  );
  assert.match(tabs[1]?.textContent ?? "", /Plan/);
  assert.ok(host.querySelector("h2")?.textContent?.includes("Plan"));

  const close = host.querySelector<HTMLButtonElement>('[role="tablist"] button:not([role="tab"])');
  assert.ok(close);
  await act(async () => close.click());
  assert.equal(host.querySelector('[role="tablist"]'), null);
  assert.match(host.textContent ?? "", /changes-pane/);
  await act(async () => root.unmount());
  host.remove();
});

void it("a finished artifact call shows a card button that names the artifact", () => {
  const html = renderToStaticMarkup(
    <ArtifactCard
      call={{
        id: "c1",
        tool: "create_artifact",
        status: "done",
        startedAt: 0,
        endedAt: 0,
        payload: {
          arguments: { title: "Plan", kind: "markdown", content: "# Plan" },
          result: { id: "a1", title: "Plan", kind: "markdown", latest_version: 1 },
        },
      } as never}
    />,
  );
  assert.match(html, /<button/);
  assert.match(html, /data-artifact-card="a1:1"/);
  assert.match(html, /aria-label="[^"]+"/);
  assert.match(html, />Plan</);
});
