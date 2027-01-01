/*
 * node --test cannot load .tsx, so run it from frontend/ through jiti:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";
import type { BlackboxRunResult } from "@/shared/types/api";

// The tab pulls in a skeleton stylesheet that Node cannot load.
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css") ? { format: "module", source: "", shortCircuit: true } : next(url, context),
});

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;

const { BestVersionTab, hasLocalDrafts, reportLocalApplyFailure } = await import(
  "./BestVersionTab"
);
const { ApiError } = await import("@/shared/lib/api");

const PATCH = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n";

function render(
  bestCandidate: string,
  localDrafts: boolean,
  details: Record<string, unknown> = {},
  localFolder = true,
  wslFolder = false,
): string {
  setClientLocale("en");
  const result = {
    optimizer_name: "gepa",
    strategy_mode: "single",
    engine_used: "gepa",
    seed_candidate: "",
    best_candidate: bestCandidate,
    details,
  } as unknown as BlackboxRunResult;
  return renderToStaticMarkup(
    <TooltipProvider>
      <BestVersionTab
        result={result}
        repository
        localFolder={localFolder}
        wslFolder={wslFolder}
        localDrafts={localDrafts}
        optimizationId="run-1"
      />
    </TooltipProvider>,
  );
}

// The test loads no message catalog, so the row shows its key; a loaded catalog shows the text.
const APPLY_HINT = /optimization\.blackbox\.repo\.apply_hint|Write the best version into your folder/;
const UNDO_NEEDED = /optimization\.blackbox\.repo\.undo_needed|Apply stopped part way/;
const UNDO_BUTTON = />(optimization\.blackbox\.repo\.undo|Undo)<\/button>/;

void describe("BestVersionTab local Apply", () => {
  void it("offers Apply for a best version with a patch", () => {
    assert.match(render(PATCH, false), APPLY_HINT);
  });

  void it("offers Apply for a baseline best when the setup wrote drafts", () => {
    assert.match(render("", true), APPLY_HINT);
  });

  void it("hides Apply when the best version is the start and there are no drafts", () => {
    const markup = render("", false);
    // The tab still shows the starting version; only the Apply row is gone.
    assert.match(markup, /blackbox-version-panel/);
    assert.doesNotMatch(markup, APPLY_HINT);
  });

  void it("offers Undo, not Apply, when a failed Apply left part of the version in the folder", () => {
    const markup = render(PATCH, false, {
      local_apply: { applied: false, applied_at: null, undo_needed: true },
    });
    assert.match(markup, UNDO_NEEDED);
    assert.match(markup, UNDO_BUTTON);
    assert.doesNotMatch(markup, APPLY_HINT);
  });

  void it("turns Apply and Undo off for a folder in WSL, with the reason, and keeps the download", () => {
    const needsUndo = { local_apply: { applied: false, applied_at: null, undo_needed: true } };
    for (const details of [{}, needsUndo]) {
      const markup = render(PATCH, false, details, true, true);
      assert.match(markup, /optimization\.blackbox\.repo\.wsl_read_only|Skynet cannot change it from Windows/);
      assert.doesNotMatch(markup, APPLY_HINT);
      const button = /<button[^>]*>(?:(?!<\/button>).)*(?:repo\.(?:apply|undo)|Apply to folder|Undo)<\/button>/.exec(markup);
      assert.match(button?.[0] ?? "", / disabled=""/);
      const download = /<button[^>]*aria-label="(?:optimization\.blackbox\.versions\.download_repo|Download)[^>]*>/.exec(markup);
      assert.ok(download, "the download button");
      assert.doesNotMatch(download[0], / disabled=""/);
    }
    assert.doesNotMatch(render(PATCH, false), /<button[^>]* disabled=""[^>]*>(?:(?!<\/button>).)*(?:repo\.apply|Apply to folder)<\/button>/);
  });
});

const BRANCH_PUSHED = /optimization\.blackbox\.repo\.branch_pushed|Branch pushed/;

void describe("BestVersionTab publish outcome", () => {
  const branch = "skynet/optimize-run-1";

  void it("names the pushed branch and links to it when no pull request opened (SKY-1259)", () => {
    const url = `https://github.com/o/r/pull/new/${branch}`;
    const markup = render(PATCH, false, { pull_request: { branch, url } }, false);
    assert.match(markup, BRANCH_PUSHED);
    assert.ok(markup.includes(branch));
    assert.ok(markup.includes(`href="${url}"`));
    assert.doesNotMatch(markup, /optimization\.blackbox\.repo\.pr_open|Draft pull request/);
  });

  void it("shows no row for a pushed branch with no link, which the backend never writes", () => {
    const markup = render(PATCH, false, { pull_request: { branch } }, false);
    assert.doesNotMatch(markup, BRANCH_PUSHED);
    assert.ok(!markup.includes(branch));
  });

  void it("names a branch that is only in the Mac app's local clone, with no link (SKY-875)", () => {
    const markup = render(PATCH, false, { pull_request: { branch, local_clone: true } }, false);
    assert.match(markup, /optimization\.blackbox\.repo\.branch_in_clone|only in your local clone/);
    assert.ok(markup.includes(branch));
    assert.doesNotMatch(markup, BRANCH_PUSHED);
    assert.doesNotMatch(markup, /href="https:\/\/github\.com/);
  });

  void it("still shows an opened pull request by its number", () => {
    const markup = render(
      PATCH,
      false,
      { pull_request: { branch, url: "https://github.com/o/r/pull/7", number: 7, draft: true } },
      false,
    );
    assert.match(markup, /optimization\.blackbox\.repo\.pr_open|Draft pull request #7/);
    assert.doesNotMatch(markup, BRANCH_PUSHED);
  });
});

void describe("hasLocalDrafts", () => {
  void it("counts a setup that only deleted files, so Apply shows under a baseline best", () => {
    assert.equal(hasLocalDrafts({ provider: "local", draft_deleted: ["old.py"] }), true);
    assert.equal(hasLocalDrafts({ provider: "local", draft_files: { "a.py": "x = 2\n" } }), true);
    assert.equal(hasLocalDrafts({ provider: "local", draft_files: {}, draft_deleted: [] }), false);
    assert.equal(hasLocalDrafts(undefined), false);
  });
});

void describe("BestVersionTab local Apply failure", () => {
  void it("reloads the run, so a saved undo_needed reaches the row", () => {
    const sent: unknown[] = [];
    const target = new EventTarget();
    target.addEventListener("optimization-updated", (event) => {
      sent.push((event as CustomEvent).detail);
    });
    const globals = globalThis as { window?: unknown };
    const previous = globals.window;
    globals.window = target;
    try {
      const conflict = new ApiError("Undo first, then Apply again.", {
        status: 409,
        code: "optimization.local_folder_failed",
      });
      reportLocalApplyFailure("run-1", conflict, false);
    } finally {
      globals.window = previous;
    }
    assert.deepEqual(sent, [{ optimizationId: "run-1" }]);
  });
});
