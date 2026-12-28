import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createJiti } from "jiti";

const jiti = createJiti(import.meta.url, {
  alias: { "@": fileURLToPath(new URL("../../../", import.meta.url)) },
  jsx: { runtime: "automatic" },
});
const { compactPageList, Pagination } =
  await jiti.import<typeof import("./Pagination")>("./Pagination.tsx");

void test("a narrow screen shows at most three page numbers of a long list, with the current one", () => {
  assert.deepEqual(compactPageList(2, 4), [1, 2, 3, 4]);
  assert.deepEqual(compactPageList(1, 14), [1, "ellipsis", 14]);
  assert.deepEqual(compactPageList(7, 14), [1, "ellipsis", 7, "ellipsis", 14]);
  assert.deepEqual(compactPageList(13, 14), [1, "ellipsis", 13, 14]);
  assert.deepEqual(compactPageList(14, 14), [1, "ellipsis", 14]);
});

/** Render page `page` of four and count the buttons with each kind of "off". */
function offButtons(page: number, busy: boolean) {
  const props = { page, size: 10, total: 40, busy, onPageChange() {} };
  const html = renderToStaticMarkup(React.createElement(Pagination, props));
  const off = [...html.matchAll(/<button[^>]*>/g)]
    .filter(([tag]) => tag.includes('aria-disabled="true"'))
    .map(([tag]) => /aria-label="([^"]*)"/.exec(tag)?.[1]);
  const count = (re: RegExp) => html.match(re)?.length ?? 0;
  return {
    buttons: count(/<button/g),
    disabled: count(/<button[^>]*\sdisabled=""/g),
    busy: off.length,
    off,
  };
}

void test("while a page loads, each button is off but keeps the focus", () => {
  const idle = offButtons(2, false);
  assert.deepEqual([idle.disabled, idle.busy], [0, 0]);
  const loading = offButtons(2, true);
  assert.equal(loading.busy, loading.buttons);
  assert.equal(loading.disabled, 0);
});

void test("the button past the first or the last page is off but keeps the focus", () => {
  const first = offButtons(1, false);
  const last = offButtons(4, false);
  assert.deepEqual([first.disabled, last.disabled], [0, 0]);
  assert.deepEqual([first.busy, last.busy], [1, 1]);
  assert.ok(first.off[0]);
  assert.notEqual(first.off[0], last.off[0], "the first page turns off back, the last one next");
});
