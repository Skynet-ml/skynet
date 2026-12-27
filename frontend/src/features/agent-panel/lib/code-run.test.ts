import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { openCalls, printedParts } from "./code-run.ts";

void test("printed prose and code with brackets stay whole", () => {
  for (const text of [
    "def f():\n    items = []\n    self.x = {}\n    return items",
    "See note [1] for more\nAnd [2]",
    "function f() {\n}\nf();",
    "found []",
  ]) {
    assert.deepEqual(printedParts(text), [text]);
  }
});

void test("printed JSON values show as values, also after a label", () => {
  assert.deepEqual(
    printedParts('found {"path":"a.py"}\nrows [{"a":1}]\nall {\n  "n": 7\n}'),
    ["found", { path: "a.py" }, "rows", [{ a: 1 }], "all", { n: 7 }],
  );
  assert.deepEqual(printedParts('Found:\n[{"a":1}]\nend'), ["Found:", [{ a: 1 }], "end"]);
});

void test("code mode and the agent have one name in each language", () => {
  const read = (locale: string) =>
    JSON.parse(readFileSync(`../i18n/locales/ui/${locale}.json`, "utf8")) as Record<string, string>;
  for (const locale of ["es", "pt", "zh-Hans"]) {
    const ui = read(locale);
    const name = ui["settings.agent.code_mode.label"]!.toLowerCase();
    for (const key of ["settings.agent.code_mode.confirm_title", "agent.code_run.unavailable"]) {
      assert.ok(ui[key]!.toLowerCase().includes(name), `${locale} ${key}: ${ui[key]}`);
    }
  }
  const zh = read("zh-Hans");
  for (const key of ["agent.code_run.unavailable", "settings.agent.code_mode.confirm_body"]) {
    assert.match(zh[key]!, /智能体/);
    assert.doesNotMatch(zh[key]!, /代理|您/);
  }
});

void test("a running call shows in addition to the six latest finished calls, and only while the script runs", () => {
  const call = (id: string, status: "running" | "done") =>
    ({ id, tool: "Read", status }) as Parameters<typeof openCalls>[0][number];
  const done = Array.from({ length: 8 }, (_, i) => call(`d${i}`, "done"));
  const live = [call("r0", "running"), call("r1", "running")];
  const ids = (running: boolean) => openCalls([...done, ...live], running).map((c) => c.id);
  assert.deepEqual(ids(true), ["d2", "d3", "d4", "d5", "d6", "d7", "r0", "r1"]);
  assert.deepEqual(ids(false), []);
});
