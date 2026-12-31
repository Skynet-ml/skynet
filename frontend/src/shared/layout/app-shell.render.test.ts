import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { it } from "node:test";

const frontend = path.resolve(path.dirname(new URL(import.meta.url).pathname), "../../..");

/** What the shell mounts and this test does not need. */
const FAKED = [
  "@/features/billing",
  "@/features/notifications",
  "@/features/agent-panel",
  "@/features/ask-for-help",
  "@/features/custom-frontends",
  "@/features/desktop-behaviour",
  "@/features/keep-awake",
  "@/features/keybindings",
  "@/features/experience",
  "@/features/machine-handoff",
  "@/features/pop-out",
  "@/features/sidebar",
  "@/features/artifacts/tabs/browser-prefs-host",
  "@/shared/layout/global-search",
  "@/shared/layout/shell-nav-controls",
  "@/shared/ui/resource-mode-switch",
  "@/shared/hooks/use-jobs-stream",
];

// node --test only loads .ts, so the .tsx render test runs in a jiti child.
void it("app shell client tests pass", () => {
  const fakes = path.join(frontend, "src/shared/layout/__fixtures__/app-shell-features.tsx");
  const result = spawnSync(
    path.join(frontend, "node_modules/.bin/jiti"),
    ["src/shared/layout/app-shell.client.test.tsx"],
    {
      cwd: frontend,
      encoding: "utf8",
      timeout: 120_000,
      env: {
        ...process.env,
        NODE_TEST_CONTEXT: undefined,
        JITI_JSX: "1",
        JITI_ALIAS: JSON.stringify({
          ...Object.fromEntries(FAKED.map((id) => [id, fakes])),
          "next/navigation": path.join(
            frontend,
            "src/features/sidebar/components/__fixtures__/next-navigation-mock.ts",
          ),
          "@/": `${path.join(frontend, "src")}/`,
        }),
      },
    },
  );
  assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
});
