import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";

const src = path.resolve("src");

/** The heading tags of a file that ask for a label size, and the class that the global rule beats. */
function lostStyles(file: string): string[] {
  const text = readFileSync(path.join(src, file), "utf8");
  return [...text.matchAll(/<h[1-3]\b[^>]*?className="([^"]*)"/g)].flatMap((tag) => {
    const classes = tag[1]!.split(/\s+/);
    if (!classes.some((name) => /^text-(xs|sm|base|\[1[0-6](\.\d+)?px\])!?$/.test(name))) return [];
    const lost = classes.filter((name) =>
      /^(text-(xs|sm|base|\[1[0-6](\.\d+)?px\])|font-(normal|medium|semibold))$/.test(name),
    );
    return lost.length ? [`${file}: ${lost.join(" ")}`] : [];
  });
}

// globals.css sets the size and weight of h1 to h3 outside a layer, so a plain utility loses to it.
void test("a small heading forces its size and weight over the global heading rules", () => {
  const files = readdirSync(src, { recursive: true, encoding: "utf8" }).filter((file) =>
    file.endsWith(".tsx"),
  );
  assert.ok(files.length > 100);
  assert.deepEqual(files.flatMap(lostStyles), []);
});
