/*
 * Mounts the dataset rename dialog in jsdom with a rename request that stays open,
 * and the dataset row that opens it.
 * DatasetRenameDialog.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// CSS has no behavior in this DOM test.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
  pretendToBeVisual: true,
});
Object.assign(dom.window, {
  __APP_MESSAGES__: buildActiveCatalog("en"),
  __APP_ENV__: {
    apiUrl: "http://localhost:8000",
    appVersion: "1",
    localMode: true,
    hostedAppUrl: "https://app.test",
  },
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The session provider listens on a BroadcastChannel, which keeps Node alive after the tests.
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
// Radix reads many DOM classes as globals.
for (const name of Object.getOwnPropertyNames(dom.window)) {
  if (name in globalThis) continue;
  Object.defineProperty(globalThis, name, {
    configurable: true,
    get: () => (dom.window as unknown as Record<string, unknown>)[name],
  });
}

let answer: (response: Response) => void = () => {};
globalThis.fetch = (() =>
  new Promise<Response>((resolve) => (answer = resolve))) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { DatasetRenameDialog } = await import("./DatasetRenameDialog");
const { DatasetCard } = await import("./DatasetCard");

after(() => dom.window.close());

void test("the dialog stays open and Save keeps its name while the rename runs", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
  const closes: boolean[] = [];
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <DatasetRenameDialog
          dataset={{ id: "d1", name: "Tickets" } as never}
          open
          onOpenChange={(open) => closes.push(open)}
          onRenamed={() => {}}
        />
      </TooltipProvider>,
    );
    await settle();
  });
  const save = () =>
    [...document.querySelectorAll<HTMLButtonElement>('[role="dialog"] button')].find(
      (button) => button.textContent === "Save",
    );
  const escape = () =>
    React.act(async () => {
      document.activeElement!.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
      await settle();
    });
  await React.act(async () => {
    save()!.click();
    await settle();
  });
  assert.equal(save()?.getAttribute("aria-busy"), "true");
  await escape();
  assert.deepEqual(closes, []);
  await React.act(async () => {
    answer(new Response(JSON.stringify({ detail: "down" }), { status: 500 }));
    await settle();
  });
  assert.equal(save()?.getAttribute("aria-busy"), null);
  await escape();
  assert.deepEqual(closes, [false]);
  await React.act(async () => root.unmount());
});

void test("a key on a button of the row does not open the dataset", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  let opened = 0;
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <DatasetCard
          dataset={
            {
              id: "d1",
              name: "Tickets",
              role: "owner",
              row_count: 1,
              column_count: 1,
              byte_size: 1,
              updated_at: "2026-12-01T00:00:00Z",
            } as never
          }
          selected={false}
          onToggleSelect={() => {}}
          onOpen={() => (opened += 1)}
          onChanged={() => {}}
        />
      </TooltipProvider>,
    );
  });
  const press = (target: Element) => {
    const event = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
    target.dispatchEvent(event);
    return event.defaultPrevented;
  };
  // An event that is not prevented lets the browser press the button.
  assert.equal(press(container.querySelector('[aria-label="Rename"]')!), false);
  assert.equal(opened, 0);
  press(container.querySelector('div[role="button"]')!);
  assert.equal(opened, 1);
  await React.act(async () => root.unmount());
});
