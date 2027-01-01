/*
 * Mounts the sidebar's chats and the Chat list settings in jsdom, with a fake engine behind the
 * local routes. organised-list.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/dashboard",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  // The subagent model chip loads provider logos, which read these at import.
  customElements: dom.window.customElements,
  matchMedia: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent: () => true,
  }),
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLAnchorElement: dom.window.HTMLAnchorElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  FocusEvent: dom.window.FocusEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  // A right-click menu places itself at a DOMRect of the pointer.
  DOMRect: dom.window.DOMRect,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The session provider listens on a BroadcastChannel, which keeps Node alive after the tests.
  BroadcastChannel: undefined,
  // The poppers of the dropdown menus and the tooltips measure size.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// CSS has no behavior in this DOM test; the real view still mounts.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { SidebarChats } = await import("@/features/sidebar/components/SidebarMode");
const { ChatListSection } = await import("./ChatListSection");
const { setWorkingShelf } = await import("../working-shelf");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { msg } = await import("@/shared/lib/messages");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { toast } = await import("react-toastify");

after(() => dom.window.close());

const NOW = new Date().toISOString();
const LATER = new Date(Date.now() + 86_400_000).toISOString();
const chat = (id: string, more: object = {}) => ({
  id,
  folder: "/repo",
  title: `Chat ${id}`,
  status: "idle",
  interactionMode: "default",
  branch: null,
  worktreePath: null,
  archived: false,
  pinned: false,
  needsAnswer: false,
  done: false,
  wakesAt: null,
  group: null,
  tags: [],
  createdAt: NOW,
  updatedAt: NOW,
  ...more,
});
const SETTINGS = {
  doneAfterDays: 7,
  doneOnMerge: true,
  snoozeChoices: [
    { kind: "after", minutes: 60 },
    { kind: "at", day: "tomorrow", time: "09:00" },
  ],
  keepWithPullRequest: false,
  snoozeAtLimit: false,
  hideTagged: false,
  hiddenTags: [] as string[],
};
const FIRST_SETTINGS = structuredClone(SETTINGS);

type Call = { method: string; args: unknown[] };
const calls: Call[] = [];
/** The code of the engine's next refusal, by method. */
const refusals = new Map<string, string>();

/** The new key of the moved chat in each answer to `setOrder`. */
const movedKeys: string[] = [];

/** Each change of the settings waits for the next one of these. */
const holds: Array<Promise<void>> = [];

const realFetch = globalThis.fetch;
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  if (url.includes("/agent/conversations")) return new Response("[]", { status: 200 });
  if (url.includes("/organise/")) {
    const method = url.split("/").at(-1)!;
    const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
    if (method !== "settings") calls.push({ method, args });
    const code = refusals.get(method);
    if (code) return new Response(JSON.stringify({ code, message: "raw engine words" }), { status: 409 });
    if (method === "changeSettings") await holds.shift();
    if (method === "changeSettings") Object.assign(SETTINGS, args[0]);
    const key = method === "setOrder" ? movedKeys.shift() : undefined;
    const order = { keys: key ? { [(args[1] as string[])[0]!]: key } : {}, rewritten: false };
    const result = method.endsWith("ettings") ? SETTINGS : method.endsWith("Order") ? order : null;
    return new Response(JSON.stringify({ result }), {
      status: 200,
    });
  }
  const move = /\/threads\/(setArchived|setPinned)$/.exec(url)?.[1];
  if (move) {
    calls.push({ method: move, args: (JSON.parse(String(init?.body)) as { args: unknown[] }).args });
    return new Response(JSON.stringify({ result: null }), { status: 200 });
  }
  // The engine's own list never comes in this test, so the saved copy stays in use.
  if (url.includes("/local/engine/") && !url.endsWith("/status")) return new Promise(() => {});
  return new Response("null", { status: 404 });
}) as typeof fetch;
after(() => {
  globalThis.fetch = realFetch;
});

/** Let the pending fetches and renders end. */
const settle = () => React.act(async () => new Promise((resolve) => setTimeout(resolve, 30)));

async function mount(children: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <TooltipProvider>{children}</TooltipProvider>
      </LocaleProvider>,
    ),
  );
  await settle();
  return {
    container,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

const { noteEngineChat, knownEngineChat } = await import("@/features/local-engine/chats");

function start(local: boolean, chats: object[]) {
  (dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
    apiUrl: "https://example.test/api",
    localMode: local,
  };
  window.localStorage.clear();
  resetLayoutHintsForTests();
  calls.length = 0;
  refusals.clear();
  Object.assign(SETTINGS, structuredClone(FIRST_SETTINGS));
  setWorkingShelf(true);
  Reflect.deleteProperty(window, "skynetDesktop");
  for (const each of chats) noteEngineChat(each as never);
}

const headings = (container: Element) =>
  [...container.querySelectorAll("[aria-expanded]")]
    .map((el) => el.textContent?.trim() ?? "")
    .filter(Boolean);
const byText = (text: string) =>
  [...document.querySelectorAll<HTMLElement>("button, [role^=menuitem]")].find((el) =>
    el.textContent?.includes(text),
  );

/** Open the menu of the row with this title. */
async function openRow(container: Element, title: string) {
  const more = [...container.querySelectorAll<HTMLElement>('button[aria-label="More actions"]')].find(
    (button) => {
      let row: Element | null = button;
      while (row && !row.textContent?.includes("Chat ")) row = row.parentElement;
      return row?.textContent?.includes(title);
    },
  );
  assert.ok(more, container.innerHTML);
  await React.act(async () => more.click());
}
async function click(text: string) {
  const el = byText(text);
  assert.ok(el, `${text}: ${document.body.textContent}`);
  await React.act(async () => {
    if (el.getAttribute("aria-haspopup") === "menu")
      el.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    else el.click();
  });
  await settle();
}

void test("without the Mac app the sidebar keeps its own list", async () => {
  start(false, [chat("a")]);
  const view = await mount(<SidebarChats active />);
  try {
    assert.equal(view.container.textContent?.includes("Chat a"), false);
    assert.equal(calls.length, 0);
  } finally {
    await view.unmount();
  }
});

void test("the engine's groups, snoozed and done chats make the sections of the list", async () => {
  start(true, [
    chat("a", { group: "Launch" }),
    chat("b", { wakesAt: LATER }),
    chat("c", { done: true }),
  ]);
  const view = await mount(<SidebarChats active />);
  try {
    const names = headings(view.container).join("|");
    for (const name of ["Launch", msg("organise_chats.snoozed"), msg("organise_chats.done")])
      assert.ok(names.includes(name), names);
    // The snoozed and the done chats wait behind their closed headings.
    assert.ok(view.container.textContent?.includes("Chat a"));
    assert.equal(view.container.textContent?.includes("Chat c"), false);
    await React.act(async () => {
      [...view.container.querySelectorAll<HTMLElement>("[aria-expanded]")]
        .find((el) => el.textContent?.includes(msg("organise_chats.done")))!
        .click();
    });
    assert.ok(view.container.textContent?.includes("Chat c"));
  } finally {
    await view.unmount();
  }
});

void test("Mark as done goes to the engine and moves the chat", async () => {
  start(true, [chat("a"), chat("b"), chat("c")]);
  const view = await mount(<SidebarChats active />);
  try {
    await openRow(view.container, "Chat a");
    await click(msg("organise_chats.mark_done"));
    assert.deepEqual(calls, [{ method: "setDone", args: ["a", true] }]);
    assert.equal(knownEngineChat("a")?.done, true);
    assert.equal(view.container.textContent?.includes("Chat a"), false);
  } finally {
    await view.unmount();
  }
});

void test("a refused change keeps the chat and says why in Skynet's words", async () => {
  start(true, [chat("a"), chat("b"), chat("c")]);
  refusals.set("setDone", "refused");
  const said: unknown[] = [];
  const error = mock.method(toast, "error", (text: unknown) => said.push(text));
  const view = await mount(<SidebarChats active />);
  try {
    await openRow(view.container, "Chat a");
    await click(msg("organise_chats.mark_done"));
    assert.deepEqual(said, [msg("organise_chats.done_refused")]);
    assert.equal(knownEngineChat("a")?.done, false);
    assert.ok(view.container.textContent?.includes("Chat a"));
  } finally {
    error.mock.restore();
    await view.unmount();
  }
});

void test("one chat leaves the automatic marking as done, and follows the settings again", async () => {
  start(true, [chat("a"), chat("b"), chat("c")]);
  const view = await mount(<SidebarChats active />);
  try {
    for (const [choice, on] of [["organise_chats.auto_done_never", false], ["organise_chats.auto_done_follow", true]] as const) {
      await openRow(view.container, "Chat a");
      await click(msg("organise_chats.auto_done"));
      await click(msg(choice));
      assert.deepEqual(calls.at(-1), { method: "setAutoDone", args: ["a", on] });
      assert.equal(knownEngineChat("a")?.autoDone, on);
    }
  } finally {
    await view.unmount();
  }
});

void test("the Snooze menu has the choices of the settings and sends the time", async () => {
  start(true, [chat("a"), chat("b"), chat("c")]);
  const view = await mount(<SidebarChats active />);
  try {
    await openRow(view.container, "Chat a");
    await click(msg("organise_chats.snooze"));
    assert.ok(byText(msg("organise_chats.snooze_tomorrow")));
    const before = Date.now();
    await click("In 1 hour");
    assert.equal(calls[0]?.method, "snooze");
    const [id, until] = calls[0]!.args as [string, string];
    assert.equal(id, "a");
    assert.ok(Math.abs(Date.parse(until) - before - 3_600_000) < 5_000, until);
  } finally {
    await view.unmount();
  }
});

void test("the list menu groups by environment and keeps the app's own items", async () => {
  start(true, [chat("a"), chat("b"), chat("c")]);
  const view = await mount(<SidebarChats active />);
  try {
    const area = view.container.querySelector('[role="group"]')!;
    await React.act(async () => {
      area.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, button: 2 }));
    });
    const menu = document.querySelector('[role="menu"]')?.textContent ?? "";
    for (const key of [
      "sidebar.chats.last_activity",
      "sidebar.chats.show",
      "chat_schedule.all",
      "sidebar.chats.archived_title",
      "sidebar.chats.mark_all_read",
      "sidebar.chats.reset_defaults",
    ] as const)
      assert.ok(menu.includes(msg(key)), `${key}: ${menu}`);
  } finally {
    await view.unmount();
  }
});

void test("the settings rows read the engine and save a change", async () => {
  start(true, [chat("a")]);
  const view = await mount(<ChatListSection />);
  try {
    const merge = [...view.container.querySelectorAll<HTMLElement>('[role="switch"]')].find(
      (toggle) =>
        document.getElementById(toggle.getAttribute("aria-labelledby") ?? "")?.textContent ===
        msg("organise_chats_settings.on_merge"),
    );
    assert.ok(merge, view.container.innerHTML);
    assert.equal(merge.getAttribute("aria-checked"), "true");
    await React.act(async () => merge.click());
    await settle();
    assert.deepEqual(calls, [{ method: "changeSettings", args: [{ doneOnMerge: false }] }]);
    assert.equal(merge.getAttribute("aria-checked"), "false");
  } finally {
    await view.unmount();
  }
});

void test("the answer of a change does not take back a later change", async () => {
  start(true, [chat("a")]);
  const view = await mount(<ChatListSection />);
  let release = () => {};
  try {
    holds.push(Promise.resolve(), new Promise((done) => (release = done)));
    const later = () => toggleOf(view.container, msg("organise_chats_settings.at_limit"));
    await React.act(async () => {
      toggleOf(view.container, msg("organise_chats_settings.keep_pr")).click();
      later().click();
    });
    await settle();
    assert.equal(calls.length, 2);
    assert.equal(later().getAttribute("aria-checked"), "true");
    release();
    await settle();
    assert.equal(later().getAttribute("aria-checked"), "true");
  } finally {
    release();
    await view.unmount();
  }
});

/** The switch of the settings row with this name. */
function toggleOf(container: Element, name: string) {
  const found = [...container.querySelectorAll<HTMLElement>('[role="switch"]')].find(
    (toggle) =>
      toggle.getAttribute("aria-label") === name ||
      document.getElementById(toggle.getAttribute("aria-labelledby") ?? "")?.textContent === name,
  );
  assert.ok(found, `${name}: ${container.textContent}`);
  return found;
}

void test("working chats wait behind their own closed heading, and the switch puts them back", async () => {
  start(true, [chat("a"), chat("b", { status: "running" }), chat("c", { status: "waiting", needsAnswer: true })]);
  const view = await mount(<SidebarChats active />);
  const has = (title: string) => view.container.textContent?.includes(title);
  try {
    const heading = [...view.container.querySelectorAll<HTMLElement>("[aria-expanded]")].find((el) =>
      el.textContent?.includes(msg("organise_chats.working")),
    );
    assert.ok(heading, view.container.textContent ?? "");
    assert.deepEqual([has("Chat a"), has("Chat b"), has("Chat c")], [true, false, true]);
    await React.act(async () => heading.click());
    assert.ok(has("Chat b"));
    await React.act(async () => setWorkingShelf(false));
    assert.ok(has("Chat b"));
    assert.equal(headings(view.container).join("|").includes(msg("organise_chats.working")), false);
  } finally {
    await view.unmount();
  }
});

void test("hidden tags take a chat and its subagents out of the list only while the switch is on", async () => {
  for (const hideTagged of [true, false]) {
    start(true, [chat("a"), chat("b", { tags: ["secret"] }), chat("c", { parentId: "b" })]);
    Object.assign(SETTINGS, { hideTagged, hiddenTags: ["secret"] });
    const view = await mount(<SidebarChats active />);
    try {
      assert.ok(view.container.textContent?.includes("Chat a"));
      assert.equal(view.container.textContent?.includes("Chat b"), !hideTagged);
      if (hideTagged) assert.equal(view.container.textContent?.includes("Chat c"), false);
    } finally {
      await view.unmount();
    }
  }
});

void test("the rows for pull requests, limits and hidden tags save in the engine", async () => {
  start(true, [chat("a", { tags: ["secret"] })]);
  const view = await mount(<ChatListSection />);
  const press = async (name: string) => {
    await React.act(async () => toggleOf(view.container, name).click());
    await settle();
  };
  try {
    await press(msg("organise_chats_settings.keep_pr"));
    await press(msg("organise_chats_settings.at_limit"));
    await press(msg("organise_chats_settings.hide_tagged"));
    assert.ok(view.container.textContent?.includes(msg("organise_chats_settings.hidden_tags_empty")));
    const add = msg("organise_chats_settings.hidden_tag_add");
    await React.act(async () => view.container.querySelector<HTMLElement>(`button[aria-label="${add}"]`)!.click());
    const field = view.container.querySelector<HTMLInputElement>(
      `input[aria-label="${msg("organise_chats_settings.hidden_tag_name")}"]`,
    )!;
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(field, " secret ");
      field.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    await click(msg("organise_chats_settings.save"));
    const remove = msg("organise_chats_settings.remove", { name: "secret" });
    await React.act(async () => view.container.querySelector<HTMLElement>(`button[aria-label="${remove}"]`)!.click());
    await settle();
    assert.deepEqual(
      calls.map(({ args }) => args[0]),
      [
        { keepWithPullRequest: true },
        { snoozeAtLimit: true },
        { hideTagged: true },
        { hiddenTags: ["secret"] },
        { hiddenTags: [] },
      ],
    );
    await press(msg("organise_chats_settings.shelf"));
    assert.equal(calls.length, 5, "the shelf stays on this computer");
  } finally {
    await view.unmount();
  }
});

void test("archive and unpin ask first only when the user turned the question on", async () => {
  const cases = [
    { pinned: false, item: "sidebar.chats.archive", method: "setArchived", args: ["a", true] },
    {
      pinned: true,
      item: "auto.features.agent.panel.components.conversationdrawer.unpin",
      method: "setPinned",
      args: ["a", false],
    },
  ] as const;
  for (const { pinned, item, method, args } of cases) {
    const kind = pinned ? "unpin" : "archive";
    const answers = {
      on: async () => ({ askBeforeArchive: true, askBeforeUnpin: true }),
      off: async () => ({ askBeforeArchive: false, askBeforeUnpin: false }),
      unreadable: async () => Promise.reject(new Error("raw")),
    };
    for (const [name, get] of Object.entries(answers)) {
      start(true, [chat("a", { pinned }), chat("b"), chat("c")]);
      Object.assign(window, { skynetDesktop: { behaviour: { get } } });
      const view = await mount(<SidebarChats active />);
      try {
        await openRow(view.container, "Chat a");
        await click(msg(item));
        if (name === "on") {
          assert.deepEqual(calls, [], "nothing goes before the answer");
          await click(msg("desktop_behaviour.cancel"));
          assert.deepEqual(calls, []);
          await openRow(view.container, "Chat a");
          await click(msg(item));
          await click(msg(`desktop_behaviour.${kind}_confirm`));
        }
        assert.deepEqual(calls, [{ method, args: [...args] }], `${kind} ${name}`);
      } finally {
        await view.unmount();
      }
    }
  }
});

void test("Alt+Down goes past the chats of another group, and the engine gets the move", async () => {
  const keys = { a1: "1", x: "2", a2: "3" };
  start(true, [
    chat("a1", { group: "Launch", orderKey: keys.a1 }),
    chat("x", { orderKey: keys.x }),
    chat("a2", { group: "Launch", orderKey: keys.a2 }),
  ]);
  // The engine has this browser's order, so a move names its chat.
  window.localStorage.setItem("app.sidebar.chats.order_in_engine", "1");
  const view = await mount(<SidebarChats active />);
  const shown = () => view.container.textContent!.match(/Chat (a1|a2|x)/g)!.filter((name) => name !== "Chat x");
  /** The last order that the engine got, without the chats of the other tests. */
  const sent = () => {
    const { method, args } = calls.at(-1)!;
    assert.equal(method, "setOrder");
    const [ids, moved] = args as [string[], string[]];
    return [ids.filter((id) => id in keys), moved];
  };
  const press = async (title: string, key: string) => {
    const row = [...view.container.querySelectorAll("li")].find((li) => li.textContent!.includes(title))!;
    await React.act(async () => {
      row
        .querySelector("button")!
        .dispatchEvent(new window.KeyboardEvent("keydown", { key, altKey: true, bubbles: true }));
    });
    await settle();
  };
  try {
    assert.deepEqual(shown(), ["Chat a1", "Chat a2"]);
    // After "a2", then between "x" and "a2".
    movedKeys.push("4", "25");
    await press("Chat a1", "ArrowDown");
    assert.deepEqual(sent(), [["x", "a2", "a1"], ["a1"]]);
    assert.deepEqual(shown(), ["Chat a2", "Chat a1"]);
    await press("Chat a1", "ArrowUp");
    assert.deepEqual(sent(), [["x", "a1", "a2"], ["a1"]]);
    assert.deepEqual(shown(), ["Chat a1", "Chat a2"]);
  } finally {
    await view.unmount();
  }
});

void test("a link that only reads cannot organise a chat", async () => {
  start(true, [chat("a")]);
  const page = dom.window as unknown as { __APP_ENV__?: unknown };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = READ_ONLY_ENV;
  const view = await mount(<SidebarChats active />);
  try {
    await openRow(view.container, "Chat a");
    for (const key of ["mark_done", "snooze", "auto_done", "group", "tags"] as const) {
      const row = byText(msg(`organise_chats.${key}`)) as HTMLButtonElement | undefined;
      assert.equal(row?.disabled, true, key);
    }
    await React.act(async () => {
      view.container
        .querySelector('[role="group"]')!
        .dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, button: 2 }));
    });
    const markAll = [...document.querySelectorAll('[role="menuitem"]')].find((item) =>
      item.textContent?.includes(msg("sidebar.chats.mark_all_read")),
    );
    assert.equal(markAll?.getAttribute("aria-disabled"), "true");
  } finally {
    await view.unmount();
    page.__APP_ENV__ = before;
  }
});
