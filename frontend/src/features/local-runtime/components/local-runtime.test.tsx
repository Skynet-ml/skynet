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

import { setClientLocale } from "@/shared/lib/runtime-locale";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { HostCliChoice, hostCliChoices, hostCliValue } = await import("./SubscriptionSourcePicker");
const { MagicWand } = await import("@/shared/ui/icons");
const { CliLogo } = await import("@/shared/ui/cli-logo");
const { HostAgentPermissionField } = await import("./HostAgentPermissionField");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");

void describe("proposer host CLI picker", () => {
  void it("lists the agent engine default, off, Codex, Claude Code and Antigravity", () => {
    setClientLocale("en");
    assert.deepEqual(hostCliChoices(), [
      { value: "default", label: "host_agent.cli.default" },
      { value: "off", label: "host_agent.cli.off" },
      { value: "codex", label: "subscription.cli.codex" },
      { value: "claude", label: "subscription.cli.claude" },
      { value: "antigravity", label: "subscription.cli.antigravity" },
    ]);
  });

  void it("shows no pick and a saved Droid choice as the engine default, and null as off", () => {
    assert.equal(hostCliValue("droid"), "default");
    assert.equal(hostCliValue(undefined), "default");
    assert.equal(hostCliValue(null), "off");
    assert.equal(hostCliValue("claude"), "claude");
    assert.equal(hostCliValue("antigravity"), "antigravity");
  });

  void it("shows the default-choice wand on the default, each CLI's own mark, and none on off", () => {
    // React useId gives each render its own gradient and mask ids, so drop them.
    const svg = (html: string) =>
      (html.match(/<svg[\s\S]*?<\/svg>/g) ?? []).map((s) => s.replace(/_R_\w*?_/g, ""));
    const wand = svg(renderToStaticMarkup(<MagicWand className="size-4" aria-hidden="true" />));
    const mark = (cli: "codex" | "claude" | "antigravity") =>
      svg(renderToStaticMarkup(<CliLogo cli={cli} size={16} />));
    const rows = Object.fromEntries(
      hostCliChoices().map(({ value, label }) => [
        value,
        svg(renderToStaticMarkup(<HostCliChoice value={value} label={label} />)),
      ]),
    );
    assert.deepEqual(rows, {
      default: wand,
      off: [],
      codex: mark("codex"),
      claude: mark("claude"),
      antigravity: mark("antigravity"),
    });
    assert.notDeepEqual(mark("codex"), mark("claude"));
    assert.notDeepEqual(mark("claude"), mark("antigravity"));
  });

  void it("labels the default choice as the agent engine in every UI catalog", () => {
    const ui = new URL("../../../../../i18n/locales/ui/", import.meta.url);
    const label = (locale: string) =>
      (JSON.parse(readFileSync(new URL(`${locale}.json`, ui), "utf8")) as Record<string, string>)[
        "host_agent.cli.default"
      ];
    assert.equal(label("en"), "Agent engine (default)");
    // he.json is the base catalog, so the key must be translated there too.
    assert.ok(label("he"));
    assert.notEqual(label("he"), label("en"));
  });
});

void describe("HostAgentPermissionField", () => {
  const field = (value: "workspace_only" | "full_access" | undefined) =>
    renderToStaticMarkup(
      <TooltipProvider>
        <HostAgentPermissionField value={value} onChange={() => {}} />
      </TooltipProvider>,
    );

  // aria-checked of each radio segment, and whether it is a tooltip trigger.
  const segments = (html: string) =>
    [...html.matchAll(/<button[^>]*role="radio"[^>]*>/g)].map(([tag]) => [
      /aria-checked="true"/.test(tag),
      /data-slot="tooltip-trigger"/.test(tag),
    ]);

  // Each option explains itself in a tooltip, so the workspace hint takes no line.
  void it("defaults to workspace only, with no warning and no hint line", () => {
    const html = field(undefined);
    assert.match(html, /aria-checked="true"[^>]*>.*host_agent\.permission\.workspace_only/s);
    assert.doesNotMatch(html, /role="alert"/);
    assert.doesNotMatch(html, /host_agent\.permission\.workspace_hint/);
    assert.deepEqual(segments(html), [
      [true, true],
      [false, true],
    ]);
  });

  void it("always warns on full access", () => {
    const html = field("full_access");
    assert.match(html, /role="alert"[^>]*>.*host_agent\.permission\.full_warning/s);
    assert.doesNotMatch(html, /host_agent\.permission\.workspace_hint/);
    // The alert already shows the warning, so the selected segment has no tooltip.
    assert.deepEqual(segments(html), [
      [false, true],
      [true, false],
    ]);
  });
});
