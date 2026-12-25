/** Backend i18n codes reach the browser through the active catalog, in one language. */

import assert from "node:assert/strict";
import fs from "node:fs";
import { registerHooks } from "node:module";
import path from "node:path";
import { test } from "node:test";

const src = path.join(process.cwd(), "src");
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (!specifier.startsWith("@/")) return nextResolve(specifier, context);
    const file = path.join(src, specifier.slice(2));
    return nextResolve(`file://${file.endsWith(".json") ? file : `${file}.ts`}`, context);
  },
  // The app's bundler imports JSON without the import attribute that Node needs.
  load(url, context, nextLoad) {
    if (!url.endsWith(".json")) return nextLoad(url, context);
    const source = `export default ${fs.readFileSync(new URL(url), "utf8")}`;
    return { format: "module", source, shortCircuit: true };
  },
});

const page: { __APP_MESSAGES__?: Record<string, string> } = {};
(globalThis as { window?: unknown }).window = page;

const { I18N_MESSAGES_BY_LOCALE } = await import("./generated/code-catalog.ts");
const UI_CATALOGS = JSON.parse(
  fs.readFileSync(path.join(src, "shared/lib/generated/ui-catalogs.json"), "utf8"),
) as Record<string, Record<string, string>>;
const { buildActiveCatalog } = await import("./messages.server.ts");
const { formatTemplate, tI18n } = await import("./i18n.ts");
const { fallbackChain, LOCALE_REGISTRY } = await import("./locale.ts");
const { msg } = await import("./messages.ts");
const { setClientLocale } = await import("./runtime-locale.ts");

test("each code keeps its text in every locale", () => {
  for (const locale of Object.keys(LOCALE_REGISTRY) as Array<keyof typeof LOCALE_REGISTRY>) {
    setClientLocale(locale);
    page.__APP_MESSAGES__ = buildActiveCatalog(locale);
    for (const code of Object.keys(I18N_MESSAGES_BY_LOCALE.he!)) {
      const source = fallbackChain(locale).find(
        (l) => I18N_MESSAGES_BY_LOCALE[l]?.[code] !== undefined,
      );
      assert.equal(
        tI18n(code),
        formatTemplate(I18N_MESSAGES_BY_LOCALE[source!]![code]!, undefined, locale),
      );
    }
  }
});

test("a code and a UI key with one name keep their own texts", () => {
  setClientLocale("en");
  page.__APP_MESSAGES__ = buildActiveCatalog("en");
  const name = "submit.preflight.incomplete";
  assert.equal(msg(name), UI_CATALOGS.en![name]);
  assert.equal(tI18n(name), I18N_MESSAGES_BY_LOCALE.en![name]);
  assert.notEqual(msg(name), tI18n(name));
});

test("no client module imports a value from the every-language catalogs", () => {
  const importers = (fs.readdirSync(src, { recursive: true }) as string[])
    .filter((file) => /\.tsx?$/.test(file) && !/\.test\.tsx?$/.test(file))
    .filter((file) =>
      /(?:import|export) (?!type\b)[^;]*?from "[^"]*generated\/(?:code-catalog|ui-catalogs\.json)"/.test(
        fs.readFileSync(path.join(src, file), "utf8"),
      ),
    );
  assert.deepEqual(importers, [path.join("shared", "lib", "messages.server.ts")]);
});
