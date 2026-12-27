import assert from "node:assert/strict";
import { globSync, readFileSync } from "node:fs";
import path from "node:path";
import { it } from "node:test";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const src = path.resolve(here, "../..");
const FAMILY = /Noto Sans (JP|KR|SC) Variable/;

const table = readFileSync(path.join(here, "index.tsx"), "utf8");
const globals = readFileSync(path.join(src, "app/globals.css"), "utf8");

void it("each locale that globals.css gives a CJK family loads that family's font list", () => {
  const wanted: string[] = [];
  for (const [, selectors = "", body = ""] of globals.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const family = FAMILY.exec(body)?.[1];
    if (!family) continue;
    const locales = selectors
      .replace(/\/\*.*?\*\//gs, "")
      .split(",")
      .map((selector) => /^\s*html\[lang="([^"]+)"\]\s*$/.exec(selector)?.[1]);
    assert.ok(
      locales.every(Boolean),
      `Noto Sans ${family} loads only for whole pages of a locale, not for: ${selectors}`,
    );
    wanted.push(...locales.map((locale) => `${locale}: ${family}`));
  }
  const rows = /FONT_BY_LOCALE[^{]*= \{([^}]*)\}/.exec(table)?.[1] ?? "";
  const loaded = [...rows.matchAll(/"?([\w-]+)"?: (\w+)/g)].map(([, locale, font]) => `${locale}: ${font}`);
  assert.ok(wanted.length > 0);
  assert.deepEqual(loaded.sort(), wanted.sort());

  for (const family of ["JP", "KR", "SC"]) {
    const file = `noto-sans-${family.toLowerCase()}`;
    assert.ok(table.includes(`const ${family} = dynamic(() => import("./${file}"));`));
    assert.ok(
      readFileSync(path.join(here, `${file}.ts`), "utf8").includes(
        `import "@fontsource-variable/${file}/index.css";`,
      ),
    );
  }
});

void it("no other file uses a CJK family, because its font list may not be on the page", () => {
  const users = globSync("**/*.{css,ts,tsx}", { cwd: src }).filter(
    (file) => !file.includes(".test.") && FAMILY.test(readFileSync(path.join(src, file), "utf8")),
  );
  assert.deepEqual(users, [path.join("app", "globals.css")]);
});
