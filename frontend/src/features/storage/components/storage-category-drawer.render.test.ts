import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { it } from "node:test";
import { fileURLToPath } from "node:url";

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../..");

/** Run one .tsx client test file in a jiti child and fail with its output. */
function runClientTest(file: string) {
  const result = spawnSync(path.join(frontend, "node_modules/.bin/jiti"), [file], {
    cwd: frontend,
    encoding: "utf8",
    env: {
      ...process.env,
      NODE_TEST_CONTEXT: undefined,
      JITI_JSX: "1",
      JITI_ALIAS: JSON.stringify({
        "@/": `${path.join(frontend, "src")}/`,
        "next/navigation": path.join(
          frontend,
          "src/features/sidebar/components/__fixtures__/next-navigation-mock.ts",
        ),
      }),
    },
  });
  assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
}

// node --test only loads .ts, so the .tsx tests run in jiti children.
void it("StorageCategoryDrawer client tests pass", () => {
  runClientTest("src/features/storage/components/storage-category-drawer.client.test.tsx");
});
