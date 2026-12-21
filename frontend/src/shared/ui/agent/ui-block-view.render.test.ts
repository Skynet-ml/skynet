import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { it } from "node:test";

const frontend = path.resolve(path.dirname(new URL(import.meta.url).pathname), "../../../..");

// node --test only loads .ts, so the .tsx render tests run in a jiti child.
for (const file of [
  "ui-block-view.test.tsx",
  "ui-block-view.client.test.tsx",
  "ui-data.test.tsx",
]) {
  void it(`${file} passes`, () => {
    const result = spawnSync(
      path.join(frontend, "node_modules/.bin/jiti"),
      [`src/shared/ui/agent/${file}`],
      {
        cwd: frontend,
        encoding: "utf8",
        env: {
          ...process.env,
          JITI_JSX: "1",
          JITI_ALIAS: JSON.stringify({ "@/": `${path.join(frontend, "src")}/` }),
        },
      },
    );
    assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
  });
}
