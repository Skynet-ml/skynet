import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { createRoot } from "react-dom/client";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const { ExpandableTextarea } = await import("@/shared/ui/expandable-textarea");
const { FieldRefusalContext, useFieldRefusal } = await import("./field-refusal");

/** Two fields as in the task step; a refusal is for the first one. */
function Fields() {
  useFieldRefusal("objective", "first");
  const refusal = React.useContext(FieldRefusalContext);
  return ["first", "second"].map((id) => (
    <ExpandableTextarea key={id} id={id} label={id} value="" onChange={() => {}} collapseOn={refusal}>
      {({ textarea, trigger }) => (
        <div data-field={id}>
          {textarea}
          {trigger}
        </div>
      )}
    </ExpandableTextarea>
  ));
}

void test("each refusal closes an expanded field and focuses the refused one", async () => {
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const refuse = (refused: boolean) =>
    React.act(async () =>
      root.render(
        <FieldRefusalContext.Provider value={refused ? { field: "objective", screen: "task" } : null}>
          <Fields />
        </FieldRefusalContext.Provider>,
      ),
    );
  const surface = () => host.querySelector('[role="dialog"]');
  await refuse(false);
  for (const id of ["first", "second", "first"]) {
    await React.act(async () => host.querySelector<HTMLElement>(`[data-field="${id}"] button`)!.click());
    assert.equal(surface()?.id, `${id}-expanded`);
    await refuse(true);
    assert.equal(surface(), null);
    assert.equal(document.activeElement?.id, "first");
  }
  await React.act(async () => root.unmount());
});
