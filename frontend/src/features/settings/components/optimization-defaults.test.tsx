/*
 * node --test cannot load .tsx, so this runs through jiti (optimization-defaults.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// Node cannot load the model picker's stylesheet.
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css") ? { format: "module", source: "", shortCircuit: true } : next(url, context),
});
(globalThis as { React?: typeof React }).React = React;
const { SessionProvider } = await import("next-auth/react");
const { ByokKeysProvider } = await import("@/features/billing");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { UserPrefsProvider } = await import("../hooks/use-user-prefs");
const { SettingsModalProvider } = await import("../hooks/use-settings-modal");
const { OptimizationDefaults } = await import("./OptimizationDefaults");

void describe("OptimizationDefaults", () => {
  void it("shows no scorer-run cap when no default is saved, like the wizard (SKY-1032)", () => {
    const html = renderToStaticMarkup(
      <SessionProvider session={null}>
        <SettingsModalProvider>
          <ByokKeysProvider>
            <TooltipProvider>
              <UserPrefsProvider>
                <OptimizationDefaults />
              </UserPrefsProvider>
            </TooltipProvider>
          </ByokKeysProvider>
        </SettingsModalProvider>
      </SessionProvider>,
    );
    assert.match(html, /id="settings-optimizer-max-runs"[^>]*value=""/);
    assert.match(html, /submit\.v2\.optimizer\.budget\.no_run_limit/);
    assert.doesNotMatch(html, /value="200"/);
  });
});
