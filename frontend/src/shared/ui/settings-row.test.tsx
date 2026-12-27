/*
 * node --test cannot load .tsx, so this runs through jiti (settings-row.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { Key, Wallet } from "@/shared/ui/icons";
import { Switch } from "@/shared/ui/primitives/switch";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
// The skeleton imports its stylesheet, which node cannot load.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { SettingsHeading, SettingsRow } = await import("./settings-row");
const { SettingsRowsSkeleton } = await import("./settings-rows-skeleton");

void describe("SettingsRowsSkeleton", () => {
  void it("says that it loads, and draws its rows in the frame of a real row", () => {
    for (const inline of [false, true]) {
      const html = renderToStaticMarkup(<SettingsRowsSkeleton rows={2} inline={inline} />);
      assert.match(html, /^<div role="status"><span class="sr-only">[^<]+<\/span><div aria-hidden="true">/);
      const row = renderToStaticMarkup(
        <SettingsRow label="Label" description="Help" icon={Key} inline={inline}>
          {null}
        </SettingsRow>,
      );
      const frame = /^<div class="([^"]+)"/.exec(row)![1]!;
      assert.equal(html.split(`class="${frame}"`).length - 1, 2);
      for (const part of ["mt-0.5", "gap-0.5"]) {
        assert.ok(row.includes(part) && html.includes(part), part);
      }
    }
  });
});

void describe("SettingsHeading", () => {
  // Not an <h3> (the global h3 rule would restyle it), so the role carries the level.
  void it("renders a level-3 heading that carries the passed id", () => {
    const html = renderToStaticMarkup(
      <SettingsHeading id="billing-profile-heading">{"Billing profile"}</SettingsHeading>,
    );
    assert.equal(html.includes("<h3"), false);
    const heading = /<p [^>]*role="heading"[^>]*>Billing profile<\/p>/.exec(html)?.[0] ?? "";
    assert.match(heading, /aria-level="3"/);
    assert.match(heading, /id="billing-profile-heading"/);
  });

  // The icon is decoration: hidden from assistive tech and outside the heading's name.
  void it("renders the icon hidden and outside the heading element", () => {
    const html = renderToStaticMarkup(
      <SettingsHeading icon={Key}>{"Saved secrets"}</SettingsHeading>,
    );
    const heading = /<p [^>]*role="heading"[^>]*>(.*?)<\/p>/.exec(html);
    assert.ok(heading, html);
    assert.equal(heading[1], "Saved secrets");
    const beforeHeading = html.slice(0, heading.index);
    assert.match(beforeHeading, /<svg[^>]*aria-hidden="true"/);
  });
});

void describe("SettingsRow", () => {
  // SetupBillingSetting names its Switch by pointing aria-labelledby at the id inside the label.
  void it("keeps the label id that a Switch's aria-labelledby points at", () => {
    const html = renderToStaticMarkup(
      <SettingsRow icon={Wallet} label={<span id="settings-setup-billing">{"Setup billing"}</span>}>
        <Switch checked aria-labelledby="settings-setup-billing" />
      </SettingsRow>,
    );
    assert.match(html, /<span id="settings-setup-billing">Setup billing<\/span>/);
    assert.match(html, /<button [^>]*role="switch"[^>]*aria-labelledby="settings-setup-billing"/);
  });
});
