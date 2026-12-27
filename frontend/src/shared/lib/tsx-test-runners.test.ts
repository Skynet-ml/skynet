import assert from "node:assert/strict";
import { existsSync, globSync, readFileSync } from "node:fs";
import path from "node:path";
import { it } from "node:test";
import { fileURLToPath } from "node:url";

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");

/** The .test.tsx files that a test file names in a string, for jiti or in an import. */
function namedTests(file: string): string[] {
  const code = readFileSync(file, "utf8").replace(/^\s*(\/\/|\/?\*).*$/gm, "");
  return [...code.matchAll(/["']([^"'\n]+\.test)(?:\.tsx)?["']/g)]
    .flatMap(([, name = ""]) => [
      path.resolve(path.dirname(file), `${name}.tsx`),
      path.resolve(frontend, `${name}.tsx`),
    ])
    .filter((target) => existsSync(target));
}

// node --test only loads .ts, so a .test.tsx file with no runner never runs.
void it("a .test.ts file runs each .test.tsx file, directly or through an import", () => {
  const find = (pattern: string) =>
    globSync(pattern, { cwd: frontend }).map((file) => path.join(frontend, file));
  const reached = new Set(find("src/**/*.test.ts"));
  // A Set also visits the files that the loop adds.
  for (const file of reached) for (const target of namedTests(file)) reached.add(target);

  const suites = find("src/**/*.test.tsx");
  assert.ok(suites.length > 0);
  assert.deepEqual(
    suites.filter((file) => !reached.has(file)).map((file) => path.relative(frontend, file)),
    [],
    "Add a .render.test.ts runner for these files",
  );
});
