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
  const count = (re: RegExp) => html.match(re)?.length ?? 0;
  return {
    buttons: count(/<button/g),
    disabled: count(/<button[^>]*\sdisabled=""/g),
    busy: count(/<button[^>]*\saria-disabled="true"/g),
  };
}

void test("while a page loads, each button is off but keeps the focus", () => {
  const idle = offButtons(2, false);
  assert.deepEqual([idle.disabled, idle.busy], [0, 0]);
  const loading = offButtons(2, true);
  assert.equal(loading.busy, loading.buttons);
  assert.equal(loading.disabled, 0);
});

void test("the first and the last page have no button past the end", () => {
  assert.equal(offButtons(1, false).disabled, 1);
  assert.equal(offButtons(4, false).disabled, 1);
});
