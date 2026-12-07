import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";

// msg() returns the key, so each assertion names the catalog entry the card shows.
const toolMetaSource = readFileSync(new URL("./tool-meta.ts", import.meta.url), "utf8");
const iconNames = [...toolMetaSource.matchAll(/^ {2}(\w+),$/gm)].map((m) => m[1]);
const stubs: Record<string, string> = {
  "@/shared/lib/messages": "export const msg = (k) => k; export const formatMsg = (k) => k;",
  "@/shared/lib/terms": "export const TERMS = new Proxy({}, { get: (_, k) => String(k) });",
  "@/shared/ui/icons": iconNames.map((name) => `export const ${name} = ${JSON.stringify(name)};`).join(""),
  "@/shared/ui/hook-icon": 'export const HookIcon = "HookIcon";',
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
    }
    return nextResolve(specifier, context);
  },
});

const { TOOL_META, getToolMeta, getToolTitle } = await import("./tool-meta.ts");

const catalogs = ["en", "he"].map(
  (locale) =>
    JSON.parse(
      readFileSync(new URL(`../../../../../i18n/locales/ui/${locale}.json`, import.meta.url), "utf8"),
    ) as Record<string, string>,
);

test("the screen moves' approval cards name the move, not the generic tool action", () => {
  const cases = [
    ["continue_to_next_screen", "agent.tool.continue_to_next_screen", "FlowArrow"],
    ["go_back_to_screen", "agent.tool.go_back_to_screen", "ClockCounterClockwise"],
  ] as const;
  for (const [tool, prefix, icon] of cases) {
    const meta = getToolMeta(tool);
    assert.equal(meta.title, `${prefix}.title`);
    assert.equal(meta.description, `${prefix}.description`);
    assert.equal(meta.confirmLabel, "agent.tool.screen_move.confirm");
    assert.equal(meta.severity, "info");
    assert.equal(meta.icon, icon);
    for (const key of [meta.title, meta.description, meta.confirmLabel]) {
      for (const catalog of catalogs) assert.ok(catalog[key], `${key} is missing from a UI catalog`);
    }
  }
});

test("the screen moves' rows keep their receipt titles", () => {
  assert.equal(getToolTitle("continue_to_next_screen"), "agent.screen_nav.continued");
  assert.equal(getToolTitle("go_back_to_screen"), "agent.screen_nav.back_running");
});

test("the chat's launch asks with its own card, and open_tab and start have titles (SKY-1149, SKY-1164)", () => {
  const cases = [["launch_optimization", "warning", "RocketLaunch"]] as const;
  for (const [tool, severity, icon] of cases) {
    const meta = getToolMeta(tool);
    const prefix = `agent.tool.${tool}`;
    assert.equal(meta.title, `${prefix}.title`);
    assert.equal(meta.description, `${prefix}.description`);
    assert.equal(meta.confirmLabel, `${prefix}.confirm`);
    assert.equal(meta.severity, severity);
    assert.equal(meta.icon, icon);
    for (const key of [meta.title, meta.description, meta.confirmLabel]) {
      for (const catalog of catalogs) assert.ok(catalog[key], `${key} is missing from a UI catalog`);
    }
  }
  assert.equal(getToolTitle("open_tab"), "agent.tool.open_tab.title");
  // A start asks nothing, so it has only a title and an icon (SKY-1164).
  assert.equal(getToolTitle("start_optimization"), "agent.tool.start_optimization.title");
  assert.equal(getToolMeta("start_optimization").icon, "FlowArrow");
  assert.equal(TOOL_META.start_optimization, undefined);
  for (const catalog of catalogs) assert.ok(catalog["agent.tool.start_optimization.title"]);
  assert.equal(getToolMeta("open_tab").icon, "ArrowSquareOut");
  for (const catalog of catalogs) assert.ok(catalog["agent.tool.open_tab.title"]);
});
