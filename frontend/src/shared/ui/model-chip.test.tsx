/*
 * node --test cannot load .tsx, so this runs through jiti (model-chip.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";

import { APP_NAME } from "@/shared/lib/brand";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { setServerMessages } from "@/shared/lib/runtime-messages";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { billingLabel } = await import("./model-chip");

void describe("billingLabel", () => {
  setServerMessages(buildActiveCatalog("en"), "en");

  void it("names the payer on hosted Skynet", () => {
    assert.equal(billingLabel("byok", false), "Your own key");
    assert.equal(billingLabel("managed", false), APP_NAME);
    assert.equal(billingLabel("subscription", false), "Local");
    assert.equal(billingLabel(undefined, false), null);
  });

  // The Mac app runs models through the user's CLI, so Skynet bills none of them.
  void it("shows the CLI for every source but BYOK in the Mac app", () => {
    assert.equal(billingLabel("byok", true), "Your own key");
    assert.equal(billingLabel("managed", true), "CLI");
    assert.equal(billingLabel("subscription", true), "CLI");
    assert.equal(billingLabel(undefined, true), null);
  });
});
