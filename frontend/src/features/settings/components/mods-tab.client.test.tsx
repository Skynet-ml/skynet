import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

const LOOK = {
  label: "Ocean",
  contrast: "normal",
  light: { "--background": "#ffffff" },
  dark: { "--background": "#101010" },
};
const mod = (name: string, on: boolean) => ({
  name,
  on,
  version: "1.0.0",
  description: `Look ${name}`,
  label: "Ocean",
  updated_at: null,
});
let stored = [mod("one", false), mod("two", false)];
let lists = 0;
// Each change waits here until the test answers it.
const changes: Array<{
  path: string;
  body: unknown;
  reply: (body: unknown, status?: number) => void;
}> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname;
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  if (path.endsWith("/agent/mods")) {
    lists += 1;
    return json({ mods: stored, limit: 20 });
  }
  if (!path.includes("/agent/mods/") && init?.method !== "DELETE") throw new Error(`unexpected request ${path}`);
  return new Promise<Response>((done) => {
    changes.push({
      path,
      body: init?.body ? JSON.parse(String(init.body)) : null,
      reply: (body, status) => done(json(body, status)),
    });
  });
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { LocaleProvider, ThemeProvider } = await import("@/shared/providers");
const { HOSTED_LINK_CHANGED_EVENT } = await import("@/shared/lib/api");
const { msg } = await import("@/shared/lib/messages");
const { CUSTOM_THEME_STORAGE_KEY } = await import("@/shared/lib/custom-theme");
const { ModsTab } = await import("./ModsTab");
const { CustomThemeNote } = await import("./CustomThemeNote");
const { useResourceAccount } = await import("@/shared/hooks/use-cached-resource");
const { reloadMods } = await import("../lib/mods-resource");
after(() => dom.window.close());

void test("the rows turn mods on, delete them, and wait for one action at a time", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const switches = () => [
    ...container.querySelectorAll<HTMLButtonElement>('button[role="switch"]'),
  ];
  const buttons = () => [...container.querySelectorAll<HTMLButtonElement>("li button")];
  const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 0)));
  try {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <ThemeProvider>
            <ModsTab />
          </ThemeProvider>
        </LocaleProvider>,
      ),
    );
    await settle();
    assert.equal(switches().length, 2);
    const description = [...container.querySelectorAll("li span")].find(
      (node) => node.textContent === "Look one",
    );
    assert.equal(description?.getAttribute("dir"), "auto");

    await React.act(async () => switches()[0]!.click());
    assert.deepEqual(changes[0]!.body, { name: "one", enabled: true });
    assert.deepEqual(
      buttons().map((button) => button.disabled),
      [false, true, true, true],
      "every other control waits",
    );
    assert.deepEqual(
      switches().map((toggle) => toggle.getAttribute("aria-checked")),
      ["true", "false"],
      "the switches move before the answer",
    );
    assert.deepEqual(
      [...container.querySelectorAll("li")].map((row) =>
        [...row.querySelectorAll("span")].some((node) => node.textContent === msg("settings.mods.on")),
      ),
      [true, false],
      "the badge agrees with the switch",
    );
    await React.act(async () => switches()[0]!.click());
    assert.equal(changes.length, 1, "a second click waits too");
    stored = [mod("one", true), mod("two", false)];
    await React.act(async () =>
      changes[0]!.reply({ ok: true, client_patch: { custom_theme: LOOK } }),
    );
    await settle();
    assert.deepEqual(
      switches().map((toggle) => toggle.getAttribute("aria-checked")),
      ["true", "false"],
    );
    assert.match(dom.window.localStorage.getItem(CUSTOM_THEME_STORAGE_KEY) ?? "", /Ocean/);
    assert.ok(buttons().every((button) => !button.disabled));

    // A refused change moves the switches back.
    await React.act(async () => switches()[1]!.click());
    assert.deepEqual(
      switches().map((toggle) => toggle.getAttribute("aria-checked")),
      ["false", "true"],
    );
    await React.act(async () => changes[1]!.reply({ detail: "failed" }, 500));
    await settle();
    assert.deepEqual(
      switches().map((toggle) => toggle.getAttribute("aria-checked")),
      ["true", "false"],
    );
    changes.splice(1, 1);

    // A failed delete keeps the row and frees the buttons.
    await React.act(async () => buttons()[1]!.click());
    assert.match(changes[1]!.path, /delete$/);
    const beforeFailure = lists;
    await React.act(async () => changes[1]!.reply({ detail: "failed" }, 500));
    await settle();
    assert.ok(lists > beforeFailure, "a refused change reads the mods again");
    assert.equal(switches().length, 2);
    assert.ok(buttons().every((button) => !button.disabled));

    await React.act(async () => buttons()[1]!.click());
    stored = [mod("two", false)];
    await React.act(async () =>
      changes[2]!.reply({ ok: true, client_patch: { custom_theme: null } }),
    );
    await settle();
    assert.equal(switches().length, 1);
    assert.equal(dom.window.localStorage.getItem(CUSTOM_THEME_STORAGE_KEY), null);

    const before = lists;
    stored = [mod("hosted", false)];
    await React.act(async () => {
      dom.window.dispatchEvent(new dom.window.Event(HOSTED_LINK_CHANGED_EVENT));
    });
    await settle();
    assert.ok(lists > before, "a link change reads the mods again");
    assert.match(container.textContent ?? "", /hosted/);

    // The assistant saves a mod turned off: no color changes, but the open tab shows it.
    stored = [mod("hosted", false), mod("fresh", false)];
    await React.act(async () => reloadMods());
    await settle();
    assert.match(container.textContent ?? "", /fresh/);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

function AccountPage({ account }: { account: string }) {
  const held = useResourceAccount(account);
  return (
    <div key={held}>
      <CustomThemeNote />
      <ModsTab />
    </div>
  );
}

void test("a late answer for the former account changes no colors of the next one", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 0)));
  const show = async (account: string) => {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <ThemeProvider>
            <AccountPage account={account} />
          </ThemeProvider>
        </LocaleProvider>,
      ),
    );
    await settle();
  };
  const colors = () => dom.window.localStorage.getItem(CUSTOM_THEME_STORAGE_KEY);
  const toggle = () =>
    container.querySelector<HTMLButtonElement>('button[role="switch"]')!.click();
  const answer = async (custom_theme: unknown) => {
    await React.act(async () => changes.at(-1)!.reply({ ok: true, client_patch: { custom_theme } }));
    await settle();
  };
  stored = [mod("one", false)];
  try {
    await show("a");
    await React.act(async () => toggle());
    await show("b");
    await answer(LOOK);
    assert.equal(colors(), null, "the look of account a stays away");

    await React.act(async () => toggle());
    await answer(LOOK);
    assert.match(colors() ?? "", /Ocean/);
    const remove = [...container.querySelectorAll("button")].find(
      (button) => button.textContent === msg("settings.account.custom_theme.remove"),
    );
    await React.act(async () => remove!.click());
    await show("c");
    await answer(null);
    assert.match(colors() ?? "", /Ocean/, "the removal of account b stays away");
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});
