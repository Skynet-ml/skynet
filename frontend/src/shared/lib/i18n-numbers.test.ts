import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { registerHooks } from "node:module";
import { afterEach, test } from "node:test";

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (!specifier.startsWith("@/")) return nextResolve(specifier, context);
    const file = new URL(`../../${specifier.slice(2)}.ts`, import.meta.url);
    return { shortCircuit: true, url: existsSync(file) ? file.href : file.href.replace(/\.ts$/, "/index.ts") };
  },
});
const { formatTemplate } = await import("./i18n.ts");
const { setClientLocale } = await import("./runtime-locale.ts");
const { formatBytes, formatStorageSize } = await import("./formatters.ts");

afterEach(() => setClientLocale("en"));

void test("amounts get digit groups, and years, lines and ids do not", () => {
  const lines = "{count, plural, one {# line} other {# lines}}";
  assert.equal(formatTemplate(lines, { count: 12345 }, "en"), "12,345 lines");
  assert.equal(formatTemplate(lines, { count: 1 }, "en"), "1 line");
  assert.equal(formatTemplate("{count} of {max}", { count: 1200, max: 8000 }, "de"), "1.200 of 8.000");
  assert.equal(formatTemplate("{from} to {to}, #{number}", { from: 2026, to: 2046, number: 2178 }, "en"), "2026 to 2046, #2178");
  assert.equal(formatTemplate("{min} to {max}", { min: 1900, max: "2100" }, "en"), "1900 to 2100");
  assert.equal(formatTemplate("{index} of {total}", { index: 1200, total: 1500 }, "en"), "1,200 of 1,500");
  assert.equal(formatTemplate("{total}", { total: 0.25 }, "en"), "0.25");
});

void test("a unit stays after its number in right-to-left text", () => {
  assert.equal(formatTemplate("עד {limit} MB", { limit: 20 }, "he"), "עד \u206820 MB\u2069");
  assert.equal(formatTemplate("נותרו {percent}%", { percent: 30 }, "he"), "נותרו \u206830%\u2069");
  assert.equal(formatTemplate("{percent}% left", { percent: 30 }, "en"), "30% left");
  setClientLocale("he");
  assert.equal(formatStorageSize(67.2 * 1024 ** 2), "\u206867.2 MB\u2069");
  assert.equal(formatBytes(1536), "\u20681.5 KB\u2069");
  setClientLocale("en");
  assert.equal(formatStorageSize(67.2 * 1024 ** 2), "67.2 MB");
});
