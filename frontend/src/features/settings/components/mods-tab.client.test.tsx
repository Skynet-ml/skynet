import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, mock, test } from "node:test";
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
/** The colors that the account holds. */
let serverTheme: unknown = null;
let themeFails = false;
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
  if (path.endsWith("/account/app-theme") && init?.method !== "DELETE") {
    return themeFails ? json({ detail: "down" }, 500) : json({ custom_theme: serverTheme });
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
const { ToastContainer, toast } = await import("react-toastify");
const { cancelHeldDeletes } = await import("@/shared/ui/undo-delete");
const { useHiddenColors } = await import("../lib/color-removal");
const { ModsTab } = await import("./ModsTab");
const { CustomThemeNote } = await import("./CustomThemeNote");
const { useResourceAccount } = await import("@/shared/hooks/use-cached-resource");
const { reloadMods } = await import("../lib/mods-resource");
after(() => dom.window.close());

void test("the rows turn mods on, and wait for one action at a time", async () => {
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

    assert.ok(buttons().every((button) => !button.disabled));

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
    dom.window.localStorage.clear();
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
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

function Settings({ account, open }: { account: string; open: boolean }) {
  const held = useResourceAccount(account);
  React.useEffect(() => cancelHeldDeletes, [held]);
  useHiddenColors();
  return open ? (
    <div key={held} role="dialog">
      <CustomThemeNote />
      <ModsTab />
    </div>
  ) : null;
}

let start = Date.now();
/** Show the note and the mods with the colors of mod "one" on, next to the messages. */
async function mountColored() {
  stored = [mod("one", true), mod("two", false)];
  serverTheme = LOOK;
  changes.length = 0;
  dom.window.localStorage.setItem(CUSTOM_THEME_STORAGE_KEY, JSON.stringify(LOOK));
  toast.dismiss();
  mock.timers.enable({ apis: ["setInterval", "Date"], now: (start += 3_600_000) });
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const settle = () =>
    React.act(async () => {
      for (let i = 0; i < 5; i += 1) await new Promise((done) => setTimeout(done, 5));
    });
  const show = async (account: string, open = true) => {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <ThemeProvider>
            <ToastContainer />
            <Settings account={account} open={open} />
          </ThemeProvider>
        </LocaleProvider>,
      ),
    );
    await settle();
  };
  await show("first");
  const press = async (label: string) => {
    const button = [...container.querySelectorAll("button")].find(
      (el) => el.textContent === label || el.getAttribute("aria-label") === label,
    );
    assert.ok(button, `no button "${label}"`);
    await React.act(async () => {
      button.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, detail: 1 }));
    });
    await settle();
  };
  return {
    show,
    press,
    settle,
    names: () => [...container.querySelectorAll("li code")].map((code) => code.textContent),
    on: () =>
      [...container.querySelectorAll('button[role="switch"]')].map(
        (toggle) => toggle.getAttribute("aria-checked") === "true",
      ),
    colors: () => /Ocean/.test(dom.window.localStorage.getItem(CUSTOM_THEME_STORAGE_KEY) ?? ""),
    message: () => container.querySelector('.Toastify__toast[data-in="true"]')?.textContent ?? "",
    timeEnds: async () => {
      await React.act(async () => {
        for (let i = 0; i < 40; i += 1) mock.timers.tick(200);
      });
      await settle();
    },
    answer: async (body: unknown, status?: number) => {
      await React.act(async () => changes.at(-1)!.reply(body, status));
      await settle();
    },
    end: async () => {
      await React.act(async () => {
        cancelHeldDeletes();
        toast.dismiss();
      });
      await React.act(async () => root.unmount());
      container.remove();
      mock.timers.reset();
      dom.window.localStorage.clear();
    },
  };
}
const removeLabel = () => msg("settings.account.custom_theme.remove");

void test("a deleted mod goes with its colors at once, and Undo brings both back", async () => {
  const view = await mountColored();
  try {
    assert.deepEqual(view.on(), [true, false]);
    await view.press("Delete one");
    assert.deepEqual(view.names(), ["two"]);
    assert.equal(view.colors(), false);
    assert.match(view.message(), /one.* will be deleted when this message closes/);
    // Undo works with the settings closed too.
    await view.show("first", false);
    await view.press("Undo");
    assert.equal(view.colors(), true);
    await view.show("first");
    assert.deepEqual(view.names(), ["one", "two"]);
    assert.deepEqual(view.on(), [true, false]);
    await view.timeEnds();
    assert.equal(changes.length, 0, "nothing went to the server");
  } finally {
    await view.end();
  }
});

void test("the delete of a mod goes out when the message closes, and a refused one takes it back", async () => {
  const view = await mountColored();
  try {
    await view.press("Delete one");
    await view.timeEnds();
    assert.deepEqual(changes.map(({ path, body }) => [path, body]), [
      ["/agent/mods/delete", { name: "one" }],
    ]);
    await view.answer({ detail: "failed" }, 500);
    assert.deepEqual(view.names(), ["one", "two"]);
    assert.equal(view.colors(), true);
    assert.match(view.message(), /Couldn't delete the mod/);

    await view.press("Delete one");
    await view.timeEnds();
    stored = [mod("two", false)];
    serverTheme = null;
    await view.answer({ ok: true, client_patch: { custom_theme: null } });
    assert.deepEqual(view.names(), ["two"]);
    assert.equal(view.colors(), false);
  } finally {
    await view.end();
  }
});

void test("a mod that was saved again in the Undo time stays", async () => {
  const view = await mountColored();
  try {
    await view.press("Delete two");
    stored = [mod("one", true), { ...mod("two", false), updated_at: "2026-12-02T00:00:00Z" } as never];
    await view.timeEnds();
    assert.equal(changes.length, 0);
    assert.deepEqual(view.names(), ["one", "two"]);
  } finally {
    await view.end();
  }
});

void test("a mod that is turned on elsewhere in the Undo time stays", async () => {
  const view = await mountColored();
  try {
    await view.press("Delete two");
    stored = [mod("one", false), mod("two", true)];
    await view.timeEnds();
    assert.equal(changes.length, 0);
    assert.deepEqual(view.names(), ["one", "two"]);
  } finally {
    await view.end();
  }
});

void test("a delete that worked is no failure when the read of the colors fails", async () => {
  const view = await mountColored();
  try {
    await view.press("Delete one");
    await view.timeEnds();
    stored = [mod("two", false)];
    themeFails = true;
    const before = lists;
    await view.answer({ ok: true, client_patch: { custom_theme: null } });
    assert.ok(lists > before, "the mods are read again");
    assert.deepEqual(view.names(), ["two"]);
    assert.equal(view.colors(), false);
    assert.doesNotMatch(view.message(), /Couldn't/);
  } finally {
    themeFails = false;
    await view.end();
  }
});

void test("Remove colors acts at once, and the account forgets them when the message closes", async () => {
  const view = await mountColored();
  try {
    await view.press(removeLabel());
    assert.equal(view.colors(), false);
    assert.deepEqual(view.on(), [false, false], "no mod colors the app");
    await view.press("Undo");
    assert.equal(view.colors(), true);
    assert.equal(changes.length, 0);

    await React.act(async () => mock.timers.tick(1000));
    await view.press(removeLabel());
    await view.timeEnds();
    assert.equal(changes.at(-1)!.path, "/account/app-theme");
    await view.answer({ detail: "down" }, 500);
    assert.equal(view.colors(), true, "a refused removal brings the colors back");
    assert.match(view.message(), /Couldn't remove the colors/);

    await view.press(removeLabel());
    await view.timeEnds();
    await view.answer({ custom_theme: null });
    assert.equal(view.colors(), false);
  } finally {
    await view.end();
  }
});

void test("colors that come in the Undo time stay, on screen and on the account", async () => {
  const view = await mountColored();
  try {
    await view.press(removeLabel());
    await React.act(async () =>
      document.querySelector<HTMLElement>('li button[role="switch"]')!.click(),
    );
    await view.answer({ ok: true, client_patch: { custom_theme: LOOK } });
    assert.equal(view.colors(), true);
    assert.equal(view.message(), "", "the removal is taken back");
    const sent = changes.length;
    await view.timeEnds();
    assert.equal(changes.length, sent);

    // Another device saved other colors: only the check before the request can see them.
    await view.press(removeLabel());
    serverTheme = { ...LOOK, label: "Ocean dawn" };
    await view.timeEnds();
    assert.equal(changes.length, sent);
    assert.match(dom.window.localStorage.getItem(CUSTOM_THEME_STORAGE_KEY) ?? "", /Ocean dawn/);
  } finally {
    await view.end();
  }
});

void test("another account gets neither the removal nor the colors of the former one", async () => {
  const view = await mountColored();
  try {
    await view.press(removeLabel());
    await view.show("second");
    assert.equal(view.message(), "");
    assert.equal(view.colors(), false);
    await view.timeEnds();
    assert.equal(changes.length, 0);
  } finally {
    await view.end();
  }
});
