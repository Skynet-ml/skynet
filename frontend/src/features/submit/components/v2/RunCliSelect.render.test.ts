import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { it } from "node:test";

const frontend = path.resolve(path.dirname(new URL(import.meta.url).pathname), "../../../../..");

// node --test only loads .ts, so the .tsx render test runs in a jiti child.
void it("RunCliSelect.client.test.tsx passes", () => {
  // Without NODE_TEST_CONTEXT the child prints its own report, so the
  // `fail 0` check below can read it.
  const { NODE_TEST_CONTEXT: _parent, ...env } = process.env;
  const result = spawnSync(
    path.join(frontend, "node_modules/.bin/jiti"),
    ["src/features/submit/components/v2/RunCliSelect.client.test.tsx"],
    {
      cwd: frontend,
      encoding: "utf8",
      timeout: 60_000,
      env: {
        ...env,
        JITI_JSX: "1",
        JITI_ALIAS: JSON.stringify({ "@/": `${path.join(frontend, "src")}/` }),
      },
    },
  );
  assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
  // Node 22 prints TAP (`#`) to a pipe; Node 24 prints its spec format (`ℹ`).
  assert.match(result.stdout, /[#ℹ] pass 1\n[#ℹ] fail 0/);
});
