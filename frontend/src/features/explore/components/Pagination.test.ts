import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const jiti = createJiti(import.meta.url, {
  alias: { "@": fileURLToPath(new URL("../../../", import.meta.url)) },
  jsx: { runtime: "automatic" },
});
const { compactPageList } = await jiti.import<typeof import("./Pagination")>("./Pagination.tsx");

void test("a narrow screen shows at most three page numbers of a long list, with the current one", () => {
  assert.deepEqual(compactPageList(2, 4), [1, 2, 3, 4]);
  assert.deepEqual(compactPageList(1, 14), [1, "ellipsis", 14]);
  assert.deepEqual(compactPageList(7, 14), [1, "ellipsis", 7, "ellipsis", 14]);
  assert.deepEqual(compactPageList(13, 14), [1, "ellipsis", 13, 14]);
  assert.deepEqual(compactPageList(14, 14), [1, "ellipsis", 14]);
});
