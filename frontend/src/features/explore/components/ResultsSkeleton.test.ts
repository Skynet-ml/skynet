import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createJiti } from "jiti";

// The shared bones compile to React.createElement.
(globalThis as { React?: typeof React }).React = React;
const jiti = createJiti(import.meta.url, {
  alias: { "@": fileURLToPath(new URL("../../../", import.meta.url)) },
  jsx: { runtime: "automatic" },
});
const { emptyExploreLayout, ResultsPaneSkeleton } =
  await jiti.import<typeof import("./ResultsSkeleton")>("./ResultsSkeleton.tsx");

const bones = (layout?: ReturnType<typeof emptyExploreLayout>) => {
  const html = renderToStaticMarkup(React.createElement(ResultsPaneSkeleton, { layout }));
  const count = (re: RegExp) => html.match(re)?.length ?? 0;
  return { rows: count(/<li/g), paragraphs: count(/<p[ >]/g), buttons: count(/<button/g) };
};

void test("a corpus that was empty draws its own empty state, not four rows", () => {
  assert.equal(bones().rows, 4);
  assert.deepEqual(bones(emptyExploreLayout("public", 10)), { rows: 0, paragraphs: 2, buttons: 1 });
  assert.deepEqual(bones(emptyExploreLayout("mine", 10)), { rows: 0, paragraphs: 1, buttons: 1 });
  assert.deepEqual(bones(emptyExploreLayout("shared", 10)), { rows: 0, paragraphs: 1, buttons: 0 });
});
