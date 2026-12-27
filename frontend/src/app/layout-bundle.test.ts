import assert from "node:assert/strict";
import { existsSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

/** The source file of an import, or null for a package. */
function sourceFile(from: string, specifier: string): string | null {
  if (!/^(@\/|\.)/.test(specifier)) return null;
  const base = specifier.startsWith("@/")
    ? path.join(src, specifier.slice(2))
    : path.resolve(path.dirname(from), specifier);
  return (
    ["", ".ts", ".tsx", "/index.ts", "/index.tsx"]
      .map((ending) => base + ending)
      .find((file) => existsSync(file) && statSync(file).isFile()) ?? null
  );
}

/** What a file imports or re-exports as a value; `import()` and types load nothing up front. */
function staticImports(code: string, file: string): string[] {
  return ts
    .createSourceFile(file, code, ts.ScriptTarget.Latest)
    .statements.flatMap((node) => {
      if (ts.isImportDeclaration(node)) {
        const clause = node.importClause;
        const names = clause?.namedBindings;
        const typesOnly =
          clause?.isTypeOnly ||
          (!clause?.name &&
            names &&
            ts.isNamedImports(names) &&
            names.elements.length > 0 &&
            names.elements.every((name) => name.isTypeOnly));
        return typesOnly ? [] : [node.moduleSpecifier];
      }
      return ts.isExportDeclaration(node) && node.moduleSpecifier && !node.isTypeOnly
        ? [node.moduleSpecifier]
        : [];
    })
    .map((specifier) => (specifier as ts.StringLiteral).text);
}

/** Each package the root layout sends to the browser, with the import path that brings it, and each file. */
function browserCode(): { packages: Map<string, string[]>; files: string[] } {
  const packages = new Map<string, string[]>();
  const seen = new Set<string>();
  const queue = [{ file: path.join(src, "app/layout.tsx"), browser: false, trail: [] as string[] }];
  for (const { file, browser: parentInBrowser, trail } of queue) {
    const code = readFileSync(file, "utf8");
    // Code goes to the browser from the first "use client" file on a path down.
    const browser = parentInBrowser || /^\s*["']use client["']/m.test(code);
    if (seen.has(`${browser} ${file}`)) continue;
    seen.add(`${browser} ${file}`);
    const here = [...trail, path.relative(src, file)];
    for (const specifier of staticImports(code, file)) {
      const next = sourceFile(file, specifier);
      if (next && /\.tsx?$/.test(next)) queue.push({ file: next, browser, trail: here });
      else if (!next && browser && !packages.has(specifier)) packages.set(specifier, here);
    }
  }
  return { packages, files: [...seen].filter((entry) => entry.startsWith("true ")) };
}

// Every page loads the root layout, the sign-in page too. CodeMirror is about
// 130 KB gzip, so only a page that shows an editor may load it.
test("the root layout sends no code editor to the browser", () => {
  const { packages } = browserCode();
  // The walk reached the deep file that once brought the editor in.
  assert.ok(packages.has("@lezer/python"));
  const editor = [...packages].filter(([name]) => /^@(codemirror|uiw)\//.test(name));
  assert.deepEqual(editor, []);
});

test("the root layout does not wait for the offline game", () => {
  const { files } = browserCode();
  assert.ok(files.some((file) => file.endsWith("/offline-screen.tsx")));
  assert.deepEqual(
    files.filter((file) => /\/(offline-page\.tsx|evolution-runner\/.*)$/.test(file)),
    [],
  );
});
