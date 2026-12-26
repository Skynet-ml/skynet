import assert from "node:assert/strict";
import { test } from "node:test";

import { sliceWidths } from "./slice-widths.ts";

/** The px of one of our widths: a max() of calc-style terms, on a track of `track` px. */
function px(width: string, track: number): number {
  const js = width
    .replace(/max\(/g, "Math.max(")
    .replace(/([\d.e-]+)%/g, (_, n: string) => `(${n}*${track / 100})`)
    .replace(/([\d.]+)px/g, "$1");
  return Function(`return ${js}`)() as number;
}

const filled = (bytes: number[], scale: number, track: number) =>
  sliceWidths(bytes, scale).reduce((sum, width) => sum + px(width, track), 0) + bytes.length - 1;

const MB = 1024 ** 2;

test("the slices and their gaps fill used / quota, with a sliver for each small category", () => {
  const bytes = [67 * MB, 211 * 1024, 9.9 * 1024];
  const widths = sliceWidths(bytes, 500 * MB);
  assert.equal(px(widths[1]!, 322), 3);
  assert.equal(px(widths[2]!, 322), 3);
  const used = bytes.reduce((sum, value) => sum + value, 0);
  assert.ok(Math.abs(filled(bytes, 500 * MB, 322) - (used / (500 * MB)) * 322) < 0.01);
});

test("a full quota fills the track and one category needs no correction", () => {
  assert.ok(Math.abs(filled([400 * MB, 100 * MB], 500 * MB, 1000) - 1000) < 0.01);
  assert.ok(Math.abs(filled([250 * MB], 500 * MB, 1000) - 500) < 0.01);
});

test("two equal largest slices correct only the first, and no slice gives no width", () => {
  assert.ok(Math.abs(filled([MB, MB, 1], 100 * MB, 1000) - 20) < 0.01);
  assert.deepEqual(sliceWidths([], 500 * MB), []);
});
