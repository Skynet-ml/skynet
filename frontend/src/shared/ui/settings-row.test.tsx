/*
 * node --test cannot load .tsx, so this runs through jiti (settings-row.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { SettingsHeading } = await import("./settings-row");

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
});
