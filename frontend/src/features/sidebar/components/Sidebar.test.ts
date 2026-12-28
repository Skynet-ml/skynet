import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import path from "node:path";
import { it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createJiti } from "jiti";

// The component graph pulls in stylesheets that Node cannot load.
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});
// Modules that render JSX at load time read the global React.
(globalThis as { React?: typeof React }).React = React;
const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: {
    // The bundled packages of scripts/test-preload.cjs.
    ...JSON.parse(process.env.SKYNET_TEST_ALIASES ?? "{}"),
    "@/": `${path.join(process.cwd(), "src")}/`,
  },
});

const { canCancelRun, canPauseRun } = await jiti.import<{
  canCancelRun: (canEdit: boolean, status: string) => boolean;
  canPauseRun: (canEdit: boolean, status: string, pausable: boolean | undefined) => boolean;
}>("./Sidebar");

void it("offers Cancel on an active or paused run the user can edit (SKY-827)", () => {
  const cases: [boolean, string, boolean][] = [
    [true, "running", true],
    [true, "pending", true],
    [true, "paused", true],
    [false, "paused", false],
    [false, "running", false],
    [true, "cancelled", false],
    [true, "success", false],
  ];
  for (const [canEdit, status, want] of cases) {
    assert.equal(canCancelRun(canEdit, status), want, `${canEdit} ${status}`);
  }
});

void it("the row menu gates its Cancel item on canCancelRun (SKY-827)", () => {
  // JobRow needs the whole sidebar context, so check the call site.
  const source = readFileSync(new URL("./Sidebar.tsx", import.meta.url), "utf8").replace(
    /\s+/g,
    " ",
  );
  const guards = [
    ...source.matchAll(
      /\{([^{}]+?) && \( <PopoverPrimitive\.Close asChild> <button type="button" onClick=\{handleCancel\}/g,
    ),
  ].map((match) => match[1]);
  assert.deepEqual(guards, ["canCancelRun(canEdit, job.status)"]);
});

void it("offers Pause only on an active, pausable run the user can edit (SKY-827)", () => {
  const cases: [boolean, string, boolean | undefined, boolean][] = [
    [true, "running", true, true],
    [true, "pending", true, true],
    [true, "running", false, false],
    [true, "running", undefined, false],
    [false, "running", true, false],
    [true, "paused", true, false],
    [true, "cancelled", true, false],
  ];
  for (const [canEdit, status, pausable, want] of cases) {
    assert.equal(canPauseRun(canEdit, status, pausable), want, `${canEdit} ${status} ${pausable}`);
  }
});

void it("the row menu gates its Pause item on canPauseRun (SKY-827)", () => {
  const source = readFileSync(new URL("./Sidebar.tsx", import.meta.url), "utf8").replace(
    /\s+/g,
    " ",
  );
  const guards = [
    ...source.matchAll(
      /\{([^{}]+?) && \( <PopoverPrimitive\.Close asChild> <button type="button" onClick=\{handlePause\}/g,
    ),
  ].map((match) => match[1]);
  assert.deepEqual(guards, ["canPauseRun(canEdit, job.status, job.pausable)"]);
});

void it("the New row follows the collapsed state", () => {
  const source = readFileSync(new URL("./Sidebar.tsx", import.meta.url), "utf8");
  // The row decides by the collapsed state alone; it picks its own label.
  assert.match(source, /\n\s*<NewChatNavItem\s+collapsed=\{isCollapsed\}/);
});

void it("an empty Optimizations list shows only the shared empty state, with no heading or filter", () => {
  const source = readFileSync(new URL("./Sidebar.tsx", import.meta.url), "utf8").replace(
    /\s+/g,
    " ",
  );
  // The heading, and so its filter and sort button, shows only with runs, while runs load, or
  // with an owner filter that can hide them all.
  assert.match(source, /\{hasRuns && \( <RunsSectionHeader /);
  assert.match(
    source,
    /const hasRuns = jobs\.length > 0 \|\| !loadedAll \|\| swapping \|\| view\.owner !== "all";/,
  );
  // Both empty lines use the component the Chats list uses, with the mode's icon.
  assert.equal([...source.matchAll(/<SidebarListEmpty icon=\{ChartLineUp\}/g)].length, 2);
  assert.doesNotMatch(source, /<EmptyState/);
});

void it("the project bones keep the heading of a closed project, and the date bones drop an empty group", async () => {
  const { sidebarRunGroups, SidebarRunsSkeleton } = await jiti.import<
    typeof import("./SidebarMoreSkeleton")
  >("./SidebarMoreSkeleton");
  assert.deepEqual(sidebarRunGroups([2, 0, 40]), [2, 28]);
  assert.deepEqual(sidebarRunGroups([2, 0, 40], true), [2, 0, 27]);
  const html = renderToStaticMarkup(
    React.createElement(SidebarRunsSkeleton, { groups: [2, 0], byProject: true }),
  );
  assert.equal(html.match(/mt-5 mb-1 flex h-8/g)?.length, 2);
  assert.equal(html.match(/<li/g)?.length, 2);
});

void it("a closed Optimizations section shows no loading rows, and loads more again after it opens", () => {
  const source = readFileSync(new URL("./Sidebar.tsx", import.meta.url), "utf8").replace(
    /\s+/g,
    " ",
  );
  // The section unmounts the scroll sentinel, so the observer must follow it.
  assert.match(source, /\[loadedAll, loadMore, jobs\.length, swapping, runsOpen\]/);
  assert.match(
    source,
    /\{runsOpen && runsBones && \( <div className="relative"> <SidebarRunsSkeleton /,
  );
  assert.match(source, /\{runsOpen && loadingMore && jobs\.length > 0 && \(/);
});
