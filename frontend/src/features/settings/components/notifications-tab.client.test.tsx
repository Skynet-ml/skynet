import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { NotificationPreferences } from "@/shared/lib/api";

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
  // The Settings dialog traps focus with these.
  NodeFilter: dom.window.NodeFilter,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLButtonElement: dom.window.HTMLButtonElement,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");


(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test", localMode: true,
};
function deferred() {
  let resolve: (body: unknown, status?: number) => void = () => {};
  const promise = new Promise<Response>((done) => {
    resolve = (body, status = 200) => done(new Response(JSON.stringify(body), {
      status, headers: { "Content-Type": "application/json" },
    }));
  });
  return { promise, resolve };
}
const env = (dom.window as unknown as { __APP_ENV__: { localMode: boolean } }).__APP_ENV__;
const SLACK_ON = {
  configured: true, connected: true, healthy: true, status: "connected",
  team_name: "Fixture team", target: "dm", channel_id: null, channel_name: null,
};
let slack: object = { configured: false };
let nextSession: object | null = null;
const searches: Array<ReturnType<typeof deferred>> = [];
const gets: Array<ReturnType<typeof deferred>> = [];
const saves: Array<ReturnType<typeof deferred>> = [];
const patches: Array<Partial<NotificationPreferences>> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "https://example.test").pathname;
  if (path.endsWith("/account/notification-preferences")) {
    const answer = deferred();
    (init?.method === "PATCH" ? saves : gets).push(answer);
    if (init?.method === "PATCH") patches.push(JSON.parse(String(init.body)));
    return answer.promise;
  }
  const json = (body: unknown) =>
    new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  if (path.endsWith("/notifications/slack")) {
    if (init?.method === "DELETE") slack = { configured: true, connected: false };
    return json(slack);
  }
  if (path === "/admin/users/search") {
    const answer = deferred();
    searches.push(answer);
    return answer.promise;
  }
  if (path === "/admin/storage-quotas") return json({ default_bytes: 1024, overrides: [] });
  // The dashboard cards of the Admin tab keep loading.
  if (path.startsWith("/admin/")) return new Promise<Response>(() => {});
  if (path === "/api/auth/csrf") return json({ csrfToken: "fixture" });
  if (path === "/api/auth/session") return json(nextSession);
  throw new Error(`unexpected request ${path}`);
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({ load(url, context, nextLoad) {
  if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
  return nextLoad(url, context);
} });
const { createRoot } = await import("react-dom/client");
const { SessionProvider, useSession } = await import("next-auth/react");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { LocaleProvider, ThemeProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { layoutHint } = await import("@/shared/lib/layout-hint");
const { NotificationsTab } = await import("./NotificationsTab");
const { SettingsModal } = await import("./SettingsModal");
const { SettingsModalProvider } = await import("../hooks/use-settings-modal");
const { EVENT_TYPES } = await import("@/features/notifications/lib/catalog");
const { forgetResource } = await import("@/shared/hooks/use-cached-resource");
const { HOSTED_LINK_CHANGED_EVENT } = await import("@/shared/lib/api");
function prefs(hold: number): NotificationPreferences {
  return {
    hold_minutes: hold, held_channels: [], ios_configured: hold === 20, stuck_fraction: 0.5, budget_alert_fraction: 0.8,
    grid: Object.fromEntries(EVENT_TYPES.map((event) => [event, {
      inbox: true, email: hold === 11 || hold === 21 || hold === 99, chrome: false, slack: false, ios: true,
    }])) as NotificationPreferences["grid"],
  };
}
const phoneCells = (container: Element) =>
  [...container.querySelectorAll<HTMLButtonElement>('[role="switch"][aria-label$=": iPhone"]')].map(
    (cell) => `${cell.getAttribute("aria-checked")} ${cell.disabled ? "locked" : "open"}`,
  );
after(() => dom.window.close());
void test("focus keeps the grid; late saves cannot replace a newly linked account", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () => root.render(
      <SessionProvider session={{ user: { email: "fixture@example.test" }, expires: "2099-01-01" }} refetchOnWindowFocus={false}>
        <TooltipProvider><NotificationsTab /></TooltipProvider>
      </SessionProvider>,
    ));
    const busy = container.querySelector('[aria-busy="true"]');
    assert.ok(busy, "the grid shows a skeleton while it loads");
    assert.equal(busy.firstElementChild?.getAttribute("aria-hidden"), "true", "a screen reader skips the bones");
    assert.equal(busy.querySelector("button, input, [tabindex]"), null, "the skeleton has nothing to focus");
    const shape = (root: Element) =>
      [...root.querySelectorAll("tr, li")].map((row) => `${row.tagName}:${row.children.length}`);
    const skeleton = shape(busy);
    await React.act(async () => gets[0]!.resolve(prefs(10)));
    const grid = container.querySelector('[data-setup="notification-grid"]')!;
    assert.deepEqual(skeleton, shape(grid), "the skeleton has the same rows and cells as the grid");
    const hold = () => container.querySelector<HTMLInputElement>("#notification-hold-minutes")!;
    assert.equal(hold().value, "10");
    await React.act(async () => window.dispatchEvent(new Event("focus")));
    assert.equal(gets.length, 2);
    assert.ok(container.querySelector('[aria-busy="true"]') === null, "focus must preserve the loaded grid");
    assert.equal(hold().value, "10");
    await React.act(async () => gets[1]!.resolve(prefs(11)));
    for (const status of [200, 400]) {
      const button = container.querySelector<HTMLButtonElement>('button[role="switch"]')!;
      await React.act(async () => button.click());
      const pending = saves.at(-1)!;
      assert.ok(pending);
      await React.act(async () => window.dispatchEvent(new Event(HOSTED_LINK_CHANGED_EVENT)));
      await React.act(async () => gets.at(-1)!.resolve(prefs(20)));
      assert.equal(hold().value, "20");
      assert.deepEqual(phoneCells(container), Array(9).fill("false locked"), "a Mac's own grid never reaches a phone");
      const before: number = gets.length;
      await React.act(async () => pending.resolve(status === 200 ? prefs(99) : { detail: "invalid" }, status));
      assert.equal(hold().value, "20", "old account save must not replace current account hold");
      assert.equal(container.querySelectorAll('button[role="switch"]')[1]?.getAttribute("aria-checked"), "false",
        "old account save must not replace or roll back current account grid");
      assert.equal(gets.length, before + 1, "refresh the current account after a stale mutation");
      await React.act(async () => gets.at(-1)!.resolve(prefs(21)));
      assert.equal(hold().value, "21");
    }
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("fast picks of the held channels build on each other, and a save starts no read", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  // The open menu renders outside the container.
  const items = () => [...document.querySelectorAll<HTMLElement>('[role="menuitemcheckbox"]')];
  const held = () => items().map((item) => item.getAttribute("aria-checked") === "true");
  const answer = (index: number, body: unknown, status?: number) =>
    React.act(async () => saves[index]!.resolve(body, status));
  try {
    await React.act(async () => root.render(
      <SessionProvider session={{ user: { email: "held@example.test" }, expires: "2099-01-01" }} refetchOnWindowFocus={false}>
        <TooltipProvider><NotificationsTab /></TooltipProvider>
      </SessionProvider>,
    ));
    await React.act(async () => gets.at(-1)!.resolve(prefs(10)));
    const [reads, first] = [gets.length, saves.length];
    const trigger = container.querySelector<HTMLElement>('button[aria-haspopup="menu"]')!;
    await React.act(async () => {
      trigger.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
      );
    });
    const start = held();
    // Both picks come before React renders the first one.
    await React.act(async () => {
      items()[0]!.click();
      items()[1]!.click();
    });
    const both = [!start[0], !start[1], ...start.slice(2)];
    assert.deepEqual(held(), both);
    assert.equal(saves.length, first + 1, "the second save waits for the first");
    const picked = (patch: Partial<NotificationPreferences>) =>
      ["email", "chrome"].map((name) => patch.held_channels!.includes(name as "email"));
    assert.deepEqual(picked(patches.at(-1)!), [!start[0], start[1]]);
    await answer(first, { ...prefs(10), ...patches.at(-1) });
    assert.deepEqual(held(), both, "the first answer does not undo the second pick");
    assert.deepEqual(picked(patches.at(-1)!), [!start[0], !start[1]]);
    await answer(first + 1, { ...prefs(10), ...patches.at(-1) });
    assert.deepEqual(held(), both);

    // A failed save goes back to the last saved picks.
    await React.act(async () => items()[0]!.click());
    assert.notDeepEqual(held(), both);
    await answer(first + 2, { detail: "failed" }, 500);
    assert.deepEqual(held(), both);
    assert.equal(gets.length, reads, "no save reads again");
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("the web grid opens the iPhone column only when the server can send to a phone", async () => {
  env.localMode = false;
  try {
    // An older server does not send the flag.
    for (const [ios_configured, cell] of [[true, "true open"], [false, "false locked"], [undefined, "false locked"]] as const) {
      const container = document.createElement("div");
      document.body.append(container);
      const root = createRoot(container);
      try {
        await React.act(async () => root.render(
          <SessionProvider session={{ user: { email: "phone@example.test" }, expires: "2099-01-01" }} refetchOnWindowFocus={false}>
            <TooltipProvider><NotificationsTab /></TooltipProvider>
          </SessionProvider>,
        ));
        await React.act(async () => gets.at(-1)!.resolve({ ...prefs(10), ios_configured }));
        assert.deepEqual(phoneCells(container), Array(9).fill(cell));
      } finally {
        await React.act(async () => root.unmount());
        container.remove();
        forgetResource("settings:notifications");
      }
    }
  } finally {
    env.localMode = true;
  }
});

const tick = (ms = 0) =>
  React.act(async () => {
    await new Promise((done) => setTimeout(done, ms));
  });
const signedIn = (email: string) => ({ user: { email }, expires: "2099-01-01" });

/** Open Settings on the Notifications tab, with a way to change the account in place. */
async function mountSettings(email: string) {
  env.localMode = false;
  window.history.replaceState(null, "", "/?settings=notifications");
  let update: ReturnType<typeof useSession>["update"];
  function Session() {
    update = useSession().update;
    return null;
  }
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(
    <SessionProvider session={signedIn(email)} refetchOnWindowFocus={false}>
      <TooltipProvider>
        <LocaleProvider initialLocale="en">
          <ThemeProvider>
            <SettingsModalProvider><Session /><SettingsModal /></SettingsModalProvider>
          </ThemeProvider>
        </LocaleProvider>
      </TooltipProvider>
    </SessionProvider>,
  ));
  // Settings draws the tab body one paint after it opens.
  for (let i = 0; i < 100 && !document.querySelector("#notification-hold-minutes"); i++) await tick(10);
  return {
    // As another browser tab that signs in: the session changes and the page stays.
    signInAs: async (next: string) => {
      nextSession = signedIn(next);
      await React.act(async () => void (await update({})));
      await tick();
    },
    hold: () => document.querySelector<HTMLInputElement>("#notification-hold-minutes"),
    toggle: () => document.querySelector<HTMLButtonElement>('[data-setup="notification-grid"] button[role="switch"]')!,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
      env.localMode = true;
    },
  };
}

void test("another account shows and saves nothing of the former one", async () => {
  slack = SLACK_ON;
  const view = await mountSettings("a@example.test");
  try {
    await React.act(async () => gets.at(-1)!.resolve(prefs(10)));
    await tick();
    assert.equal(view.hold()?.value, "10");
    assert.match(document.body.textContent!, /Fixture team/);
    const sent = patches.length;
    // One save runs, one waits behind it, and a typed hold waits for its timer.
    await React.act(async () => view.toggle().click());
    await React.act(async () => view.toggle().click());
    assert.equal(patches.length, sent + 1);
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(view.hold(), "45");
      view.hold()!.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    assert.equal(view.hold()?.value, "45");

    const reads = gets.length;
    await view.signInAs("b@example.test");
    assert.equal(gets.length, reads + 1, "the new account's settings are read");
    assert.equal(view.hold()?.value, "", "the grid waits for the new account's settings");
    assert.doesNotMatch(document.body.textContent!, /Fixture team/);
    await tick(1000);
    await React.act(async () => saves.at(-1)!.resolve(prefs(10)));
    await tick();
    assert.equal(patches.length, sent + 1, "no waiting save goes out as the new account");
    assert.equal(gets.length, reads + 1, "the former account's save starts no read");
    await React.act(async () => gets.at(-1)!.resolve(prefs(77)));
    await tick();
    assert.equal(view.hold()?.value, "77");

    await view.signInAs("a@example.test");
    assert.equal(view.hold()?.value, "", "the settings of b do not show for a");
  } finally {
    await view.unmount();
  }
});

void test("a disconnected Slack stays disconnected after the next save", async () => {
  slack = SLACK_ON;
  const view = await mountSettings("slack@example.test");
  const press = (label: RegExp) =>
    React.act(async () =>
      [...document.querySelectorAll<HTMLElement>("[role=dialog] button")]
        .find((el) => label.test(el.getAttribute("aria-label") ?? el.textContent ?? ""))!
        .click(),
    );
  try {
    await React.act(async () => gets.at(-1)!.resolve(prefs(10)));
    await tick();
    assert.match(document.body.textContent!, /Fixture team/);
    await press(/^disconnect slack$/i);
    await tick();
    await press(/^disconnect$/i);
    await tick(20);
    assert.doesNotMatch(document.body.textContent!, /Fixture team/);
    await React.act(async () => view.toggle().click());
    await React.act(async () => saves.at(-1)!.resolve(prefs(10)));
    await tick();
    assert.doesNotMatch(document.body.textContent!, /Fixture team/);
  } finally {
    await view.unmount();
  }
});

void test("the settings search lists matches, opens the first with Enter, and Escape empties it first", async () => {
  const view = await mountSettings("search@example.test");
  try {
    await React.act(async () => gets.at(-1)!.resolve(prefs(10)));
    const field = () => document.querySelector<HTMLInputElement>('input[aria-label="Search settings"]');
    const tab = (name: string) =>
      [...document.querySelectorAll<HTMLElement>("[data-settings-rail] [role=tab]")].find(
        (item) => item.textContent === name,
      )!;
    const list = () => document.querySelector<HTMLElement>("[data-settings-rail] [role=tablist]")!;
    const type = (text: string) =>
      React.act(async () => {
        Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(field(), text);
        field()!.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
    const press = (key: string) =>
      React.act(async () => {
        field()!.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
      });
    assert.equal(list().classList.contains("hidden"), false);

    await type("zzzzqqqq");
    assert.equal(document.querySelector("[data-settings-rail] [role=status]")?.textContent, "No matches");
    await press("Enter");
    assert.equal(tab("Notifications").getAttribute("aria-selected"), "true", "no match opens nothing");

    await type("privacy");
    assert.ok(list().classList.contains("hidden"), "the matches take the place of the tabs");
    await press("Enter");
    assert.equal(tab("Privacy & data").getAttribute("aria-selected"), "true");
    const open = () => document.querySelector<HTMLElement>('[role=tabpanel][data-state="active"]');
    for (let i = 0; i < 100 && !open(); i++) await tick(10);
    assert.ok(
      document.getElementById(open()!.getAttribute("aria-labelledby")!),
      "the open panel keeps its name while the search shows",
    );

    await press("Escape");
    assert.equal(field()?.value, "", "the first Escape empties the search");
    assert.equal(list().classList.contains("hidden"), false);
    await press("Escape");
    await tick();
    assert.equal(field(), null, "the next Escape closes Settings");
  } finally {
    await view.unmount();
  }
});

void test("the Slack row keeps a place only when the last answer had it", async () => {
  const rows = () => document.querySelectorAll("[role=dialog] section").length;
  const answers = {
    on: SLACK_ON,
    add: { configured: true, connected: false },
    none: { configured: false },
  };
  for (const [name, answer] of Object.entries(answers)) {
    slack = answer;
    // The former round leaves a read that never ends; this round must not join it.
    forgetResource("settings:notifications");
    const first = await mountSettings(`slack-${name}@example.test`);
    await React.act(async () => gets.at(-1)!.resolve(prefs(10)));
    await tick();
    const loaded = rows();
    assert.equal(document.body.textContent!.includes(msg("notifications.slack.add")), name === "add");
    assert.equal(/Fixture team/.test(document.body.textContent!), name === "on");
    await first.unmount();
    // After a page reload nothing is cached: only the shape is known.
    forgetResource("settings:notifications");
    const next = await mountSettings(`next-${name}@example.test`);
    try {
      assert.equal(rows(), loaded);
      assert.doesNotMatch(document.body.textContent!, /Fixture team/);
      assert.equal(
        document.body.textContent!.includes(msg("notifications.slack.add")),
        name === "add",
        "only an account with no Slack yet waits with the place of the Add button",
      );
    } finally {
      await next.unmount();
    }
  }
});

void test("the admin user search shows a long wait, and an older answer never replaces it", async () => {
  env.localMode = false;
  window.history.replaceState(null, "", "/?settings=admin");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const session = {
    user: { email: "admin@example.test", role: "admin" },
    backendAccessToken: "fixture",
    expires: "2099-01-01",
  };
  const until = async (check: () => unknown) => {
    for (let i = 0; i < 200 && !check(); i++) await tick(10);
    assert.ok(check());
  };
  const field = () =>
    document.querySelector<HTMLInputElement>('[name="storage-quota-username-search"]');
  const type = (text: string) =>
    React.act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
        field(),
        text,
      );
      field()!.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
  const searching = msg("settings.admin.storage.searching");
  const line = () => document.querySelector(`[role=progressbar][aria-label="${searching}"]`);
  const found = (username: string) => ({ matches: [{ username, source: "directory" }] });
  try {
    await React.act(async () =>
      root.render(
        <SessionProvider session={session} refetchOnWindowFocus={false}>
          <TooltipProvider>
            <LocaleProvider initialLocale="en">
              <ThemeProvider>
                <SettingsModalProvider>
                  <SettingsModal />
                </SettingsModalProvider>
              </ThemeProvider>
            </LocaleProvider>
          </TooltipProvider>
        </SessionProvider>,
      ),
    );
    const open = () =>
      [...document.querySelectorAll<HTMLButtonElement>("button")].find(
        (button) =>
          button.textContent!.includes(msg("settings.admin.storage.view_list")) && !button.disabled,
      );
    await until(open);
    await React.act(async () => open()!.click());
    await until(field);
    await type("old");
    await until(() => searches.length === 1);
    await type("new");
    await until(() => searches.length === 2);
    await React.act(async () => searches[0]!.resolve(found("old-user")));
    assert.doesNotMatch(document.body.textContent!, /old-user/);
    assert.ok(!line());
    const realNow = performance.now.bind(performance);
    let skipped = 2000;
    mock.method(performance, "now", () => realNow() + skipped);
    await tick(600);
    assert.ok(line(), "the wait for the newer text goes on");
    await React.act(async () => searches[1]!.resolve(found("new-user")));
    await until(() => document.body.textContent!.includes("new-user"));
    assert.ok(!line());
    const learned = () => layoutHint<number[]>("wait:admin-user-search")?.length;
    assert.equal(learned(), 1);

    await type("bad");
    await until(() => searches.length === 3);
    skipped += 9000;
    await tick(600);
    assert.ok(line());
    await React.act(async () => searches[2]!.resolve({ detail: "down" }, 400));
    await until(() =>
      document.body.textContent!.includes(msg("settings.admin.storage.no_suggestions")),
    );
    assert.equal(learned(), 1, "a failed search teaches no time");
  } finally {
    mock.restoreAll();
    await React.act(async () => root.unmount());
    container.remove();
    env.localMode = true;
  }
});
