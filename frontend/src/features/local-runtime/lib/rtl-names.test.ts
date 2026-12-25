import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const FILES = [
  "../components/ProviderSetup.tsx",
  "../components/CliAccounts.tsx",
  "../components/CliPicker.tsx",
  "../../submit/components/v2/RunCliSelect.tsx",
];

/**
 * `dir` on a full-width line also sets where the line starts, so in Hebrew an
 * English CLI name went to the far side of the row, away from its logo.
 */
void test("a full-width name stays beside its logo in a right-to-left list", () => {
  const lines = FILES.flatMap((file) => {
    const source = readFileSync(new URL(file, import.meta.url), "utf8");
    return (source.match(/<(?:p|span)\s[^>]*>/g) ?? [])
      .filter((tag) => /\sdir="(?:auto|ltr)"/.test(tag) && /\btruncate\b/.test(tag))
      .filter((tag) => tag.startsWith("<p") || /\bflex-1\b/.test(tag))
      .map((tag) => ({ file, tag }));
  });
  assert.equal(new Set(lines.map((line) => line.file)).size, FILES.length);
  assert.deepEqual(
    lines.filter((line) => !/\brtl:text-right\b/.test(line.tag)),
    [],
  );
});
