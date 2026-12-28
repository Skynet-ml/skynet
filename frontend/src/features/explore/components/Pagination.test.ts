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

void test("the page buttons are disabled while a page loads", () => {
  const disabled = (busy: boolean) => {
    const props = { page: 2, size: 10, total: 40, busy, onPageChange() {}, onSizeChange() {} };
    const html = renderToStaticMarkup(
      React.createElement(Pagination as React.ComponentType<typeof props>, props),
    );
    return html.match(/<button[^>]*\sdisabled=""/g)?.length ?? 0;
  };
  assert.equal(disabled(false), 0);
  assert.ok(disabled(true) >= 3);
});
