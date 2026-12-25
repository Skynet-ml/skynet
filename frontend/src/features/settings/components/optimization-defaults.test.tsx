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
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});
(globalThis as { React?: typeof React }).React = React;
const { SessionProvider } = await import("next-auth/react");
const { ByokKeysProvider } = await import("@/features/billing");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { UserPrefsProvider } = await import("../hooks/use-user-prefs");
const { SettingsModalProvider } = await import("../hooks/use-settings-modal");
const { OptimizationDefaults } = await import("./OptimizationDefaults");

function render(): string {
  return renderToStaticMarkup(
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
}

void describe("OptimizationDefaults", () => {
  void it("renders in the web app and in the Mac app", () => {
    const previousMode = process.env.APP_LOCAL_MODE;
    for (const mode of [undefined, "1"]) {
      if (mode === undefined) delete process.env.APP_LOCAL_MODE;
      else process.env.APP_LOCAL_MODE = mode;
      assert.match(render(), /id="settings-optimization"/);
    }
    if (previousMode === undefined) delete process.env.APP_LOCAL_MODE;
    else process.env.APP_LOCAL_MODE = previousMode;
  });
});
