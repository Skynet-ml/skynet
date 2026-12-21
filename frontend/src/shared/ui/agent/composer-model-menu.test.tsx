/*
 * node --test cannot load .tsx, so this runs through jiti (composer-model-menu.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import type { MenuSide } from "@/features/local-runtime";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import type { CatalogModel } from "@/shared/types/api";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { ComposerModelMenu, hiddenPickEffortStale, menuDefaultModel, modelSections } = await import(
  "./composer-model-menu"
);

const LISTED: CatalogModel[] = [
  {
    value: "openrouter/anthropic/claude-sonnet-4.5",
    label: "Claude Sonnet 4.5",
    display_name: "Claude Sonnet 4.5",
    provider: "anthropic",
    supports_thinking: true,
    supports_vision: true,
    available: true,
  },
  {
    value: "openrouter/anthropic/claude-opus-4.1",
    label: "claude-opus-4.1",
    provider: "anthropic",
    supports_thinking: false,
    supports_vision: false,
    available: true,
  },
];

const TWO_LABS: CatalogModel[] = [
  {
    value: "openrouter/anthropic/claude-sonnet-4.5",
    label: "Claude Sonnet 4.5",
    display_name: "Claude Sonnet 4.5",
    provider: "anthropic",
    supports_thinking: true,
    reasoning_efforts: ["low", "high"],
    supports_vision: true,
    available: true,
  },
  {
    value: "openrouter/openai/gpt-5",
    label: "GPT-5",
    display_name: "GPT-5",
    provider: "openai",
    supports_thinking: true,
    reasoning_efforts: ["low", "high", "max"],
    supports_vision: true,
    available: true,
  },
];

function render(
  value: string | null,
  models?: CatalogModel[],
  effort: string | null = null,
  side?: MenuSide,
): string {
  setClientLocale("en");
  return renderToStaticMarkup(
    <ComposerModelMenu
      value={value}
      onChange={() => {}}
      effort={effort}
      onEffortChange={() => {}}
      models={models}
      side={side}
    />,
  );
}

void describe("hiddenPickEffortStale", () => {
  const thinking = LISTED[0]!;
  const plain = LISTED[1]!;
  void it("sets aside a hidden pick's effort that the shown model does not take", () => {
    assert.equal(hiddenPickEffortStale(true, "max", thinking, ["low", "high"]), true);
    assert.equal(hiddenPickEffortStale(true, "high", plain, ["low", "high"]), true);
  });
  void it("sets aside a hidden pick's effort while the menu names no model", () => {
    assert.equal(hiddenPickEffortStale(true, "high", undefined, []), true);
  });
  void it("keeps an effort that fits and a listed pick's effort", () => {
    assert.equal(hiddenPickEffortStale(true, "high", thinking, ["low", "high"]), false);
    assert.equal(hiddenPickEffortStale(false, "max", thinking, ["low", "high"]), false);
    assert.equal(hiddenPickEffortStale(true, null, thinking, ["low"]), false);
  });
});

void describe("modelSections", () => {
  const web = (value: string, patch: Partial<CatalogModel> = {}): CatalogModel => ({
    value,
    label: value,
    provider: "openrouter",
    supports_thinking: true,
    supports_vision: false,
    available: true,
    ...patch,
  });
  const keys = (rows: CatalogModel[]) => modelSections(rows).map(({ key, rows }) => [key, rows.map((m) => m.value)]);

  void it("groups rows by lab, own-key rows by key, and keeps the first row's group first", () => {
    const rows = [
      web("openrouter/anthropic/claude-haiku-5.5"),
      web("openrouter/google/gemini-4"),
      web("openrouter/anthropic/claude-opus-5.5"),
      web("anthropic/claude-sonnet-5.5", { provider: "anthropic", byok_provider: "anthropic" }),
      web("openrouter::openrouter/anthropic/claude-haiku-5.5", { byok_provider: "openrouter" }),
      web("silk::openai/silk-large", { provider: "silk", byok_provider: "silk" }),
      web("openrouter::openrouter/google/gemini-4", { byok_provider: "openrouter" }),
    ];
    assert.deepEqual(keys(rows), [
      ["lab:anthropic", ["openrouter/anthropic/claude-haiku-5.5", "openrouter/anthropic/claude-opus-5.5"]],
      ["lab:google", ["openrouter/google/gemini-4"]],
      ["key:anthropic", ["anthropic/claude-sonnet-5.5"]],
      [
        "key:openrouter",
        ["openrouter::openrouter/anthropic/claude-haiku-5.5", "openrouter::openrouter/google/gemini-4"],
      ],
      ["key:silk", ["silk::openai/silk-large"]],
    ]);
  });
});

void describe("ComposerModelMenu", () => {
  void it("names the first listed model when the local build lists its models", () => {
    const html = render(null, LISTED);
    assert.match(html, />Claude Sonnet 4\.5</);
    assert.doesNotMatch(html, /agent\.model_menu\.effort_default/);
  });

  void it("keeps a saved pick without an effort slider and names no effort", () => {
    const html = render("openrouter/anthropic/claude-opus-4.1", LISTED, "high");
    assert.match(html, />claude-opus-4\.1</);
    assert.doesNotMatch(html, /agent\.model_menu\.effort_/);
  });

  void it("keeps the catalog default with no list, as in hosted builds", () => {
    // The catalog loads in an effect, so the first render names the default.
    // The UI catalog does not load under jiti, so its strings render as their keys.
    const html = render(null);
    assert.match(html, />agent\.model_menu\.effort_default</);
  });

  void it("names the effort that the request sends while no model is shown", () => {
    const html = render(null, undefined, "high");
    assert.match(html, />agent\.model_menu\.effort_high</);
  });

  void it("names a listed pick from the second lab with its effort on the Local side", () => {
    const html = render("openrouter/openai/gpt-5", TWO_LABS, "max", "local");
    assert.match(html, />GPT-5</);
    assert.match(html, />agent\.model_menu\.effort_max</);
  });

  void it("hides a non-OpenRouter pick on the Local side and sets aside an effort the shown model does not take", () => {
    const html = render("google/gemini-3-pro", TWO_LABS, "max", "local");
    assert.match(html, />Claude Sonnet 4\.5</);
    assert.doesNotMatch(html, /agent\.model_menu\.effort_/);
    // With no side the same pick is stale, so the effort is not set aside.
    assert.match(render("google/gemini-3-pro", TWO_LABS, "max"), /agent\.model_menu\.effort_max/);
  });
});

// SKY-1350: the chip and /model name one default model through this rule.
void describe("menuDefaultModel", () => {
  const [sonnet, opus] = LISTED as [CatalogModel, CatalogModel];

  void it("skips a given list's unavailable first row, as the chip does", () => {
    const models = [{ ...opus, available: false }, sonnet];
    assert.equal(menuDefaultModel(models, [sonnet])?.value, sonnet.value);
  });

  void it("names the first side row when the given list is empty", () => {
    assert.equal(menuDefaultModel([], [opus, sonnet])?.value, opus.value);
  });

  void it("names the catalog's flagged default, not its first row, with no list", () => {
    const flagged = { ...sonnet, is_default: true };
    assert.equal(menuDefaultModel(undefined, [opus, flagged])?.value, sonnet.value);
    assert.equal(menuDefaultModel(undefined, [opus]), null);
  });
});
