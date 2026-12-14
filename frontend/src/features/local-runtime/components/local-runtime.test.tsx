/*
 * node --test cannot load .tsx, so this runs through jiti (local-runtime.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { CliLogo } = await import("@/shared/ui/cli-logo");

void describe("CLI brand marks", () => {
  void it("gives Codex, Claude Code and Antigravity each its own mark", () => {
    // React useId gives each render its own gradient and mask ids, so drop them.
    const mark = (cli: "codex" | "claude" | "antigravity") =>
      (renderToStaticMarkup(<CliLogo cli={cli} size={16} />).match(/<svg[\s\S]*?<\/svg>/g) ?? []).map(
        (s) => s.replace(/_R_\w*?_/g, ""),
      );
    assert.notDeepEqual(mark("codex"), []);
    assert.notDeepEqual(mark("codex"), mark("claude"));
    assert.notDeepEqual(mark("claude"), mark("antigravity"));
  });
});

void describe("proposer subscription menu", () => {
  void it("labels the menu and its off item in the base and English catalogs", () => {
    const ui = new URL("../../../../../i18n/locales/ui/", import.meta.url);
    const catalog = (locale: string) =>
      JSON.parse(readFileSync(new URL(`${locale}.json`, ui), "utf8")) as Record<string, string>;
    for (const key of ["subscription.proposer.label", "subscription.proposer.off"]) {
      // he.json is the base catalog, so the key must be translated there too.
      assert.ok(catalog("he")[key], key);
      assert.ok(catalog("en")[key], key);
      assert.notEqual(catalog("he")[key], catalog("en")[key], key);
    }
  });
});
