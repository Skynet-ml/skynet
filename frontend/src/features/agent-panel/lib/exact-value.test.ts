import assert from "node:assert/strict";
import { test } from "node:test";

import { visibleText } from "./exact-value.ts";

const RLO = String.fromCodePoint(0x202e);
const TAG = String.fromCodePoint(0xe0041);

test("a hidden character and the text of its code never look the same", () => {
  // Every text of up to four of these parts, so also each run of backslashes before a code or a hidden character.
  const parts = ["\\", RLO, "\\u202e", "\\u202E", TAG, "\\U000e0041", "\r", "\\u000d", "\u240d", "u202e", "n", " "];
  const texts = new Set([""]);
  for (let round = 0; round < 4; round += 1)
    for (const text of [...texts]) for (const part of parts) texts.add(text + part);

  const shown = new Map<string, string>();
  for (const text of texts) {
    const view = visibleText(text);
    assert.equal(shown.get(view), undefined, `${JSON.stringify(text)} and ${JSON.stringify(shown.get(view))}`);
    shown.set(view, text);
  }
});

test("only a backslash that could start a code is doubled", () => {
  assert.equal(visibleText("\\u202e"), "\\\\u202e");
  assert.equal(visibleText(RLO), "\\u202e");
  assert.equal(visibleText(`\\${RLO}`), "\\\\\\u202e");
  assert.equal(visibleText("a\rb"), "a\\u000db");
  assert.equal(visibleText("a\u240db"), "a\u240db");
  for (const text of ["C:\\new\\users\\t", "\\ \\\n\\\t", "\\d+\\.\\w", "\\u20", "ends with \\"])
    assert.equal(visibleText(text), text);
});
