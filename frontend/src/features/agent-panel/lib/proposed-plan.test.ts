import assert from "node:assert/strict";
import { test } from "node:test";

const {
  proposedPlanTitle,
  displayedPlanMarkdown,
  canCollapsePlan,
  collapsedPlanPreview,
  proposedPlanFilename,
  normalizePlanForExport,
} = await import("./proposed-plan.ts");

test("the title is the plan's first heading, as in T3", () => {
  assert.equal(proposedPlanTitle("# Add caching ##\n\nBody"), "Add caching");
  assert.equal(proposedPlanTitle("Just text\n# Later"), "Later");
  assert.equal(proposedPlanTitle("Just text"), null);
});

test("the body drops the title and a Summary heading after it", () => {
  assert.equal(displayedPlanMarkdown("# Title\n\n## Summary\n\nDo X.\n- step").markdown, "Do X.\n- step");
  assert.equal(displayedPlanMarkdown("No title\nline").markdown, "No title\nline");
  assert.equal(displayedPlanMarkdown("Title\n=====\n\nSummary\n-------\n\nBody").markdown, "Body");
});

test("a plan over 20 lines or 900 characters folds", () => {
  assert.equal(canCollapsePlan("a\n".repeat(5)), false);
  assert.equal(canCollapsePlan("a\n".repeat(21)), true);
  assert.equal(canCollapsePlan("x".repeat(901)), true);
});

test("the preview keeps 10 lines and closes an open code fence", () => {
  const lines = Array.from({ length: 15 }, (_, i) => `line ${i}`);
  const plan = ["# T", "```ts", ...lines, "```"].join("\n");
  assert.equal(
    collapsedPlanPreview(plan),
    ["```ts", ...lines.slice(0, 9), "```", "", "..."].join("\n"),
  );
  assert.equal(collapsedPlanPreview("# Only"), "Only");
});

test("the file name is a slug of the title", () => {
  assert.equal(proposedPlanFilename("# Add Redis caching!\nx"), "add-redis-caching.md");
  assert.equal(proposedPlanFilename("no heading"), "plan.md");
  assert.equal(normalizePlanForExport("a\n\n\n"), "a\n");
});

test("the title can be a setext heading and comes out decoded, as in T3", () => {
  assert.equal(proposedPlanTitle("Title\n=====\n\nBody"), "Title");
  assert.equal(
    proposedPlanTitle("# Fix \\*.ts &amp; `a\\*b` in **R&amp;D**"),
    "Fix *.ts & `a\\*b` in **R&D**",
  );
  assert.equal(proposedPlanTitle("# &#32;"), null);
});

test("a heading inside a code block is not the title", () => {
  for (const [open, inner, close] of [
    ["```bash", "~~~", "```"],
    ["````bash", "```", "````"],
    ["```md", "```\u00a0", "``` \t"],
  ]) {
    const code = `${open}\n# Back up database\n${inner}\n# Still code\n${close}\n`;
    assert.equal(proposedPlanTitle(`${code}\n## Real Plan Title\n`), "Real Plan Title");
  }
});

test("the preview closes only a code block the cut leaves open", () => {
  const cut = (plan: Array<string>, maxLines: number) =>
    collapsedPlanPreview(plan.join("\n"), maxLines);
  assert.equal(
    cut(["- Step", "  ```ts", "  const a = 1;", "  const b = 2;", "  ```", "", "Done."], 3),
    ["- Step", "  ```ts", "  const a = 1;", "  ```", "", "..."].join("\n"),
  );
  assert.equal(
    cut(["- ```sh", "  npm i", "  ```", "- Next", "- More"], 4),
    ["- ```sh", "  npm i", "  ```", "- Next", "", "..."].join("\n"),
  );
  assert.equal(
    cut(["- ~~~sh", "  npm i", "- Next", "", "Step 1", "Step 2"], 4),
    ["- ~~~sh", "  npm i", "- Next", "", "Step 1", "", "..."].join("\n"),
  );
});

test("the file name keeps every script's letters and marks, as in T3", () => {
  assert.equal(proposedPlanFilename("# Café Résumé Plan\n"), "cafe-resume-plan.md");
  assert.equal(proposedPlanFilename("# Łódź\n"), "lodz.md");
  assert.equal(proposedPlanFilename("# हिन्दी योजना\n"), "हिन्दी-योजना.md");
  assert.equal(proposedPlanFilename("# 한국어 계획\n"), "한국어-계획.md");
  assert.equal(proposedPlanFilename("# Исправить вход\n"), "исправить-вход.md");
});

test("the file name is cut at 240 UTF-8 bytes without a split character", () => {
  assert.equal(proposedPlanFilename(`# ${"a".repeat(237)}𠮷b\n`), `${"a".repeat(237)}.md`);
  const name = proposedPlanFilename(`# ${"\u05ea\u05db\u05e0\u05d9\u05ea ".repeat(60)}\n`);
  assert.ok(new TextEncoder().encode(name.slice(0, -3)).length <= 240, name);
  assert.ok(!name.endsWith("-.md"), name);
});

test("the file name avoids Windows device names", () => {
  assert.equal(proposedPlanFilename("# CON\n"), "con-plan.md");
  assert.equal(proposedPlanFilename("# LPT1\n"), "lpt1-plan.md");
  assert.equal(proposedPlanFilename("# COM³\n"), "com³-plan.md");
  assert.equal(proposedPlanFilename("# Console\n"), "console.md");
});
