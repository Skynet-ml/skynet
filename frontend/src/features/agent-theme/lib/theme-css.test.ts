import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { JSDOM } from "jsdom";

import { cleanRules, loadsFile } from "./theme-css.ts";

const dom = new JSDOM("<!doctype html><style></style>");
Object.assign(globalThis, { CSSRule: { KEYFRAMES_RULE: 7, NAMESPACE_RULE: 10 } });
// jsdom's declarations have no item(), which each browser has.
const firstStyle = dom.window.document.querySelector("style")!;
firstStyle.textContent = "a { color: red }";
Object.getPrototypeOf((firstStyle.sheet!.cssRules[0] as CSSStyleRule).style).item = function (
  this: Record<number, string>,
  at: number,
) {
  return this[at] ?? "";
};

function clean(css: string): string {
  const style = dom.window.document.querySelector("style")!;
  style.textContent = css;
  const { sheet } = style;
  cleanRules(sheet!);
  return Array.from(sheet!.cssRules, (rule) => rule.cssText).join("\n");
}

void test("a value that can load a file is found, however it hides", () => {
  for (const value of [
    "url(https://example.test/a)",
    'url("//example.test/a")',
    "url(/*x*/a.png)",
    'image-set("a.png" 1x)',
    'src("a.png")',
    "\\75rl(a.png)",
    "url(a'b.png) 'x'",
    'url("data:,a") url(b)',
    "URL( 'http://example.test' )",
    "url(\u00a0data:x)",
  ]) {
    assert.equal(loadsFile(value), true, value);
  }
  for (const value of [
    "red",
    'url("data:image/png;base64,AA==")',
    "url(#mask)",
    "url( data:image/png;base64,AA== )",
    '"url(x)"',
    '"\\201C"',
    "/* url(x) */ 1px",
    "var(--theme-background-image) center / cover",
  ]) {
    assert.equal(loadsFile(value), false, value);
  }
});

void test("a rule keeps its harmless declarations; an import and a remote font go", () => {
  const css = clean(`@import "https://example.test/a.css";
    @font-face { font-family: x; src: url(https://example.test/f.woff2); }
    .a { color: red; background-image: url(https://example.test/a); --x: url(https://example.test/b); }
    @media print { .b { color: blue; background-image: url(https://example.test/c); } }
    @keyframes k { from { background-image: url(https://example.test/d); opacity: 0; } }`);
  assert.doesNotMatch(css, /example\.test|@import/);
  assert.match(css, /color: red/);
  assert.match(css, /color: blue/);
  assert.match(css, /opacity: 0/);
});

void test("the parts that T3 names for a style sheet are on Skynet's page", () => {
  const parts: ReadonlyArray<readonly [string, string]> = [
    ["features/sidebar/components/Sidebar.tsx", "app-sidebar-rail"],
    ["features/agent-panel/components/ConversationDrawer.tsx", "data-thread-item"],
    ["features/agent-panel/components/ChatHeader.tsx", "data-chat-header"],
    ["features/agent-panel/components/GeneralistPanel.tsx", "data-agent-chat"],
    ["shared/ui/agent/agent-thread.tsx", "data-agent-thread"],
    ["shared/ui/agent/chat-transcript.tsx", "data-user-message="],
    ["shared/ui/agent/chat-transcript.tsx", "data-agent-reply"],
    ["shared/ui/agent/user-bubble.tsx", "data-user-message-bubble"],
    ["shared/ui/agent/message-markdown.tsx", "md-code"],
    ["shared/ui/agent/composer.tsx", "data-chat-composer-form"],
    ["shared/ui/agent/composer.tsx", 'data-slot="composer-host"'],
    ["features/thread-details/components/DetailsTab.tsx", "data-chat-details"],
    ["features/artifacts/tabs/terminal-tab.tsx", "data-thread-terminal-drawer"],
    ["features/settings/components/SettingsModal.tsx", "data-settings-page-scroll"],
  ];
  for (const [file, part] of parts) {
    assert.ok(readFileSync(new URL(`../../../${file}`, import.meta.url), "utf8").includes(part), part);
  }
});
