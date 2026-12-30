/*
 * node --test cannot load .tsx, so this runs through jiti (still-icons.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { globSync, readFileSync } from "node:fs";
import path from "node:path";
import { before, describe, it } from "node:test";
import tailwind from "@tailwindcss/postcss";
import postcss, { type Declaration, type Root, type Rule } from "postcss";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { Bell, GitBranch, Minus, Plus, X, XCircle, XSquare } from "@/shared/ui/icons";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { Button } = await import("./primitives/button");
const { ChoiceIconTile } = await import("@/features/submit/components/v2/ChoiceIconTile");

const MOVES = ["rotate", "scale", "translate"];
const GLOBALS = path.resolve("src/app/globals.css");
const STILL = "svg[data-still-icon]";

/** The app's real stylesheet, compiled as the build compiles it. */
let css: Root;

/** Return the cascade layer a rule sits in, or null when it is outside every layer. */
function layerOf(rule: Rule): string | null {
  for (let node = rule.parent; node && node.type !== "root"; node = node.parent as typeof node) {
    if (node.type === "atrule" && "name" in node && node.name === "layer") return String(node.params);
  }
  return null;
}

/** List every declaration of the properties that sits under a rule whose selector passes. */
function declarations(props: string[], matches: (selector: string) => boolean) {
  const found: Array<{ decl: Declaration; layer: string | null }> = [];
  css.walkDecls((decl) => {
    if (!props.includes(decl.prop)) return;
    let selector = "";
    let rule: Rule | null = null;
    for (let node = decl.parent; node && node.type !== "root"; node = node.parent as typeof node) {
      if (node.type !== "rule") continue;
      rule = node as Rule;
      selector = `${rule.selector} ${selector}`;
    }
    if (rule && matches(selector)) found.push({ decl, layer: layerOf(rule) });
  });
  return found;
}

void describe("X and - icons on hover", () => {
  before(async () => {
    const result = await postcss([tailwind()]).process(readFileSync(GLOBALS, "utf8"), { from: GLOBALS });
    css = result.root as Root;
  });

  void it("marks every X and - icon, in any button, and no other icon", () => {
    for (const Icon of [Minus, X, XCircle, XSquare]) {
      const html = renderToStaticMarkup(
        <Button size="icon" autoTooltip={false} aria-label="x">
          <Icon />
        </Button>,
      );
      assert.match(html, /<svg[^>]* data-still-icon=""/, Icon.displayName);
    }
    for (const Icon of [Bell, Plus]) {
      assert.doesNotMatch(renderToStaticMarkup(<Icon />), /data-still-icon/);
    }
  });

  void it("holds the marked icons still over the hover motion of the shared button", () => {
    const hover = declarations(["scale"], (s) => s.includes("hover") && s.includes("scale-110") && s.includes("svg"));
    assert.ok(hover.length > 0, "other icons still grow on hover");
    for (const { decl, layer } of hover) {
      assert.equal(layer, "utilities");
      assert.ok(!decl.important);
    }
    // Outside every layer, so it wins over each utility whatever its specificity.
    const still = declarations(MOVES, (s) => s.trim() === STILL);
    assert.deepEqual(
      still.map(({ decl, layer }) => [decl.prop, decl.value, layer]),
      MOVES.map((prop) => [prop, "none", null]),
    );
  });

  void it("does not turn the X of a close button on hover", () => {
    const moves = declarations(
      [...MOVES, "transform", "animation"],
      (s) => s.includes(".close-button") && s.includes(":hover"),
    );
    assert.deepEqual(moves.map(({ decl }) => decl.toString()), []);
  });

  void it("gives no X, + or - its own hover motion in the source", () => {
    const found: string[] = [];
    for (const file of globSync("src/**/*.tsx")) {
      if (file.includes(".test.")) continue;
      for (const [tag] of readFileSync(file, "utf8").matchAll(/<(?:X|Plus|Minus|XCircle|XSquare|FolderPlus)\s[^>]*>/g)) {
        if (/(hover|highlighted)[^\s"]*:-?(rotate|scale|translate|animate)-/.test(tag)) found.push(`${file}: ${tag}`);
      }
    }
    assert.deepEqual(found, []);
  });

  void it("lifts every repository source card on hover, also the ones with a plus icon", () => {
    const source = readFileSync("src/features/submit/components/v2/RepoTargetCard.tsx", "utf8");
    const card = source.slice(source.indexOf("function SourceCard("));
    assert.match(card, /\n\s+"hover:-translate-y-0\.5 /);
  });

  void it("gives the plus of the create-new cards no hover motion from its wrapper or its card", () => {
    const source = readFileSync("src/features/submit/components/v2/RepoTargetCard.tsx", "utf8");
    const motion = /hover:-?(rotate|scale|translate|animate)-/;
    const icon = source.match(/^function NewRepoIcon\([\s\S]*?^}/m)?.[0] ?? "";
    assert.match(icon, /<Plus /);
    assert.doesNotMatch(icon, motion);
    const cards = [...source.matchAll(/^( *)<SourceCard\n[\s\S]*?^\1\/>/gm)].map(([card]) => card);
    const plusCards = cards.filter((card) => /<(NewRepoIcon|FolderPlus) /.test(card));
    assert.equal(plusCards.length, 2);
    for (const card of plusCards) {
      assert.doesNotMatch(card, /\bgesture=/);
      assert.doesNotMatch(card, motion);
    }
  });

  void it("moves a choice-card tile on hover only when its icon has a gesture", () => {
    const motion = /group-hover:-?(rotate|scale|translate|animate)-/;
    const tile = (gesture?: "open") =>
      renderToStaticMarkup(
        <ChoiceIconTile selected={false} gesture={gesture}>
          <GitBranch />
        </ChoiceIconTile>,
      ).replace(/motion-reduce:\S+/g, "");
    assert.doesNotMatch(tile(), motion);
    assert.match(tile("open"), motion);
  });
});
