import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { it } from "node:test";
import { createJiti } from "jiti";
import * as React from "react";

const frontend = path.resolve(path.dirname(new URL(import.meta.url).pathname), "../../../..");
const stub = path.join(
  frontend,
  "src/features/optimizations/components/__fixtures__/style-stub.ts",
);

// node --test only loads .ts, so the .tsx render test runs in a jiti child.
void it("OverviewTab render tests pass", () => {
  const result = spawnSync(
    path.join(frontend, "node_modules/.bin/jiti"),
    ["src/features/optimizations/components/OverviewTab.test.tsx"],
    {
      cwd: frontend,
      encoding: "utf8",
      env: {
        ...process.env,
        JITI_JSX: "1",
        JITI_ALIAS: JSON.stringify({
          "@/": `${path.join(frontend, "src")}/`,
          "react-loading-skeleton/dist/skeleton.css": stub,
        }),
      },
    },
  );
  assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
});

void it("a run with view status other shows no status line (SKY-1031)", async () => {
  const jiti = createJiti(import.meta.url, {
    jsx: true,
    alias: {
      "@/": `${path.join(frontend, "src")}/`,
      "react-loading-skeleton/dist/skeleton.css": stub,
    },
  });
  (globalThis as { React?: typeof React }).React = React;
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { TooltipProvider } = await jiti.import<{
    TooltipProvider: React.ComponentType<{ children: React.ReactNode }>;
  }>("@/shared/ui/primitives/tooltip");
  const { OverviewTab } = await jiti.import<{
    OverviewTab: React.ComponentType<Record<string, unknown>>;
  }>("./OverviewTab");
  const { overviewFixture } = await jiti.import<{
    overviewFixture: (name: string) => {
      job: { status: string };
      scorePoints: unknown;
      payload: unknown;
    };
  }>("./__fixtures__/overview");
  const render = (status: string) => {
    const fixture = overviewFixture("oa-gepa");
    return renderToStaticMarkup(
      React.createElement(
        TooltipProvider,
        null,
        React.createElement(OverviewTab, {
          job: { ...fixture.job, status },
          isActive: false,
          scorePoints: fixture.scorePoints,
          payload: fixture.payload,
        }),
      ),
    );
  };
  const statusLine = '<p class="text-sm text-muted-foreground">';
  assert.ok(!render("success").includes(statusLine), "a successful run has no status line");
  const failed = render("failed");
  assert.ok(failed.includes(statusLine), "a failed run has a status line");
  assert.ok(failed.includes("overviewtab.template.3"), "a failed run says it failed");
});
