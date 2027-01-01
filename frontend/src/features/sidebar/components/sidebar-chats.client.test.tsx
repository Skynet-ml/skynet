/*
 * Mounts the sidebar Chats view in jsdom: its heading, and the Fork item of
 * a chat row's menu (the copy opens), and rows that show no repository name.
 * Also mounts the New row and its menu, the collapsed
 * rail's plus, the "Group by" choice and a group heading's right-click menu.
 * Also mounts the Optimizations section heading, an optimization row and its
 * menu, the shared empty state, and
 * checks an icon on every row of the Chats and Optimizations view menus.
 * sidebar-chats.render.test.ts runs this file through jiti inside
 * `npm run test:unit`, with next/navigation swapped for
 * __fixtures__/next-navigation-mock.ts.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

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
  // The drag of a row moves it on animation frames.
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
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
// The tests press Cmd, the command key of a Mac.
Object.defineProperty(dom.window.navigator, "userAgent", { configurable: true, value: "Macintosh" });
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
const { SidebarChats } = await import("./SidebarMode");
const { NewChatNavItem, RunsSectionHeader } = await import("./SidebarHeadingActions");
const { SidebarListEmpty } = await import("./WorkspaceGroupHeader");
const { JobRow } = await import("./Sidebar");
const { SessionProvider } = await import("next-auth/react");
const { ChatsCircle } = await import("@/shared/ui/icons");
const { DEFAULT_RUN_VIEW } = await import("../lib/run-view");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { toast } = await import("react-toastify");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { writeResourcePick } = await import("@/shared/lib/resource-mode");
const { rememberLayout } = await import("@/shared/lib/layout-hint");
const { readDevicePrefs, setDevicePrefs } = await import("@/shared/lib/device-prefs");
// The same file that next/navigation resolves to in this run, so it holds the same pushes.
const { pushes } = await import("./__fixtures__/next-navigation-mock");

after(() => dom.window.close());

const VIEW_KEY = "app.sidebar.chats.view";
const GROUP_ORDER_KEY = "app.sidebar.chats.group_order";
const CHAT_ORDER_KEY = "app.sidebar.chats.order";

/**
 * Mount the Chats view.
 *
 * Args:
 *   active: False loads no list.
 *   stored: The saved view.
 *   groupOrder: The saved order of the groups the user moved.
 *   side: Links a web account on the Mac, with this side picked in the header.
 */
async function mount(
  active = false,
  stored?: object,
  groupOrder?: string[],
  side?: "local" | "hosted",
) {
  window.localStorage.clear();
  if (stored) window.localStorage.setItem(VIEW_KEY, JSON.stringify(stored));
  if (groupOrder) window.localStorage.setItem(GROUP_ORDER_KEY, JSON.stringify(groupOrder));
  if (side) {
    window.localStorage.setItem("skynet.resource-mode", side);
    window.localStorage.setItem(
      "skynet.local.hosted-identity",
      JSON.stringify({ username: "x", email: "x", name: "x" }),
    );
  }
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <TooltipProvider>
          <SidebarChats active={active} />
        </TooltipProvider>
      </LocaleProvider>,
    ),
  );
  return {
    container,
    unmount: () => {
      React.act(() => root.unmount());
      container.remove();
    },
  };
}

void test("the nav row is New with a menu, and New optimization that opens /submit while the agent is off", async (t) => {
  t.after(() => delete process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  /** Render the row under the flag value, click it, and return its visible label. */
  const renderAndClick = async (flag: string) => {
    process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = flag;
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en" key={flag}>
          <TooltipProvider>
            <NewChatNavItem collapsed={false} tooltipSide="right" />
          </TooltipProvider>
        </LocaleProvider>,
      ),
    );
    const button = container.querySelector<HTMLButtonElement>('[data-setup="new-chat"]');
    assert.ok(button, container.innerHTML);
    await React.act(async () => button.click());
    return [button.textContent, button.getAttribute("aria-haspopup")];
  };
  try {
    pushes.length = 0;
    assert.deepEqual(await renderAndClick("0"), ["New optimization", null]);
    assert.deepEqual(await renderAndClick("1"), ["New", "menu"]);
    // With the agent on a click opens the menu; it never leaves the page by itself.
    assert.deepEqual(pushes, ["/submit"]);
  } finally {
    React.act(() => root.unmount());
    container.remove();
  }
});

void test("the collapsed rail shows the New plus, named by its aria-label", async (t) => {
  t.after(() => delete process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT);
  process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "0";
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    pushes.length = 0;
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <NewChatNavItem collapsed tooltipSide="right" />
          </TooltipProvider>
        </LocaleProvider>,
      ),
    );
    const button = container.querySelector<HTMLButtonElement>(
      'button[aria-label="New optimization"]',
    );
    assert.ok(button, container.innerHTML);
    assert.equal(button.textContent, "");
    await React.act(async () => button.click());
    assert.deepEqual(pushes, ["/submit"]);
  } finally {
    React.act(() => root.unmount());
    container.remove();
  }
});

for (const collapsed of [false, true]) {
  void test(`the ${collapsed ? "collapsed rail" : "nav row"} is one button that opens New chat and New optimization beside it, each with its icon first`, async (t) => {
    t.after(() => delete process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT);
    process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "1";
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    /** Open the row's menu. */
    const openMenu = async () => {
      const row = container.querySelector<HTMLElement>('[data-setup="new-chat"]');
      assert.ok(row, container.innerHTML);
      // Radix opens a dropdown on pointerdown or a key, not on click; jsdom has no PointerEvent.
      await React.act(async () => {
        row.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
    };
    try {
      pushes.length = 0;
      await React.act(async () =>
        root.render(
          <LocaleProvider initialLocale="en">
            <TooltipProvider>
              <NewChatNavItem collapsed={collapsed} tooltipSide="right" />
            </TooltipProvider>
          </LocaleProvider>,
        ),
      );
      const buttons = container.querySelectorAll("button");
      assert.equal(buttons.length, 1);
      assert.equal(collapsed ? buttons[0]!.getAttribute("aria-label") : buttons[0]!.textContent, "New");
      await openMenu();
      assert.equal(document.querySelector('[role="menu"]')?.getAttribute("data-side"), "right");
      const items = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')];
      assert.deepEqual(
        items.map((item) => item.textContent),
        ["New chat", "New optimization"],
      );
      for (const item of items) {
        assert.equal(item.firstElementChild?.tagName.toLowerCase(), "svg", item.outerHTML);
        assert.ok(item.firstElementChild?.classList.contains("size-4"), item.outerHTML);
      }
      await React.act(async () => menuItem("New optimization").click());
      await openMenu();
      await React.act(async () => menuItem("New chat").click());
      assert.deepEqual(pushes, ["/submit", "/chat?new=1"]);
    } finally {
      React.act(() => root.unmount());
      container.remove();
    }
  });
}

const NOW = new Date().toISOString();
const rawChat = (id: string, title: string, workspace: unknown = null) => ({
  id,
  title,
  pinned: false,
  archived_at: null,
  created_at: NOW,
  updated_at: NOW,
  workspace,
});

/**
 * Serve one saved chat, "a", and answer its fork with `forkStatus`.
 *
 * Args:
 *   forkStatus: The HTTP status of the fork reply.
 *   workspace: The raw workspace of chat "a"; its fork gets the same one.
 *
 * Returns:
 *   The bodies of the fork requests, and a function that puts the real fetch back.
 */
function serveChats(forkStatus: number, workspace: unknown = null) {
  const real = globalThis.fetch;
  const forkBodies: Array<{ user_turns: number }> = [];
  const saved = [rawChat("a", "Tune the prompt", workspace)];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/agent/conversations/a/fork") && init?.method === "POST") {
      forkBodies.push(JSON.parse(String(init.body)) as { user_turns: number });
      const forked = rawChat("f1", "Tune the prompt (fork)", workspace);
      if (forkStatus === 200) saved.unshift(forked);
      return new Response(JSON.stringify(forked), { status: forkStatus });
    }
    if (url.includes("/agent/conversations")) {
      return new Response(JSON.stringify(saved), { status: 200 });
    }
    return new Response("null", { status: 404 });
  }) as typeof fetch;
  return { forkBodies, restore: () => (globalThis.fetch = real) };
}

/** Let the pending fetches and renders end. */
async function settle() {
  await React.act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
}

/** Open the first chat row's menu and click Fork. */
async function clickFork(container: Element) {
  const more = container.querySelector<HTMLElement>('button[aria-label="More actions"]');
  assert.ok(more, container.innerHTML);
  await React.act(async () => more.click());
  const item = [...document.querySelectorAll<HTMLElement>("button")].find(
    (b) => b.textContent === "Fork",
  );
  assert.ok(item, document.body.innerHTML);
  await React.act(async () => item.click());
  await settle();
}

void test("Fork in a chat row's menu saves a copy of the whole chat and opens it", async () => {
  const server = serveChats(200);
  pushes.length = 0;
  const view = await mount(true);
  try {
    await settle();
    await clickFork(view.container);
    assert.equal(server.forkBodies.length, 1);
    // The count is past any chat's last user turn, so the server copies every turn.
    assert.ok(Number.isSafeInteger(server.forkBodies[0]!.user_turns));
    assert.ok(server.forkBodies[0]!.user_turns > 1_000_000);
    assert.deepEqual(pushes, ["/chat?chat=f1"]);
    assert.ok(view.container.textContent!.includes("Tune the prompt (fork)"));
  } finally {
    view.unmount();
    server.restore();
  }
});

void test("a fork of a chat with a repository opens a row that shows only its title", async () => {
  const server = serveChats(200, {
    repo_provider: "github",
    repository: "acme/widgets",
    repo_path: null,
  });
  const view = await mount(true);
  try {
    await settle();
    await clickFork(view.container);
    // A title that fits has no tooltip, so the row is found by its text.
    const rows = [...view.container.querySelectorAll("li")].filter(
      (row) => row.textContent === "Tune the prompt (fork)",
    );
    assert.equal(rows.length, 1, view.container.innerHTML);
    // Sidebar rows show the title and the menu only; the workspace view groups by repository.
    assert.equal(view.container.querySelector('[title="acme/widgets"]'), null);
  } finally {
    view.unmount();
    server.restore();
  }
});

void test("a failed fork shows the failure toast and opens nothing", async () => {
  const server = serveChats(500);
  const errors: string[] = [];
  const realError = toast.error;
  toast.error = ((content: string) => {
    errors.push(content);
    return "";
  }) as typeof toast.error;
  pushes.length = 0;
  const view = await mount(true);
  try {
    await settle();
    await clickFork(view.container);
    assert.equal(server.forkBodies.length, 1);
    assert.deepEqual(errors, ["Could not fork the chat. Try again."]);
    assert.deepEqual(pushes, []);
    assert.ok(!view.container.textContent!.includes("(fork)"));
  } finally {
    view.unmount();
    toast.error = realError;
    server.restore();
  }
});

/** Find the open menu item whose text is `label`, in the menus that portal to the body. */
function menuItem(label: string) {
  const item = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((el) =>
    el.textContent?.trim().startsWith(label),
  );
  assert.ok(item, `${label}: ${document.body.innerHTML}`);
  return item;
}

/** Right-click the first group heading, or the list when it has none, then pick `option` in "Group by". */
async function pickGroupBy(container: Element, option: string) {
  const trigger =
    container.querySelector<HTMLElement>("button[aria-expanded]:not([aria-haspopup])") ??
    container.querySelector<HTMLElement>('[role="group"][aria-label="Chats"]');
  assert.ok(trigger, container.innerHTML);
  await React.act(async () => {
    trigger.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, button: 2 }));
  });
  await React.act(async () => menuItem("Group by").click());
  await React.act(async () => menuItem(option).click());
  await settle();
}

/** Right-click the group heading named `label` and click `action` in its menu. */
async function groupAction(container: Element, label: string, action: string) {
  const heading = [...container.querySelectorAll<HTMLElement>("button[aria-expanded]")].find(
    (b) => b.textContent === label,
  );
  assert.ok(heading, container.innerHTML);
  await React.act(async () => {
    heading.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, button: 2 }));
  });
  await React.act(async () => menuItem(action).click());
  await settle();
}

/** The names of the group headings, top to bottom. */
const groupNames = (container: Element) =>
  [...container.querySelectorAll<HTMLElement>("button[aria-expanded]:not([aria-haspopup])")].map(
    (b) => b.textContent,
  );

/** Click the group heading named `label`, which opens or closes the group. */
async function clickHeading(container: Element, label: string) {
  const heading = [...container.querySelectorAll<HTMLElement>("button[aria-expanded]")].find(
    (b) => b.textContent === label,
  );
  assert.ok(heading, container.innerHTML);
  await React.act(async () => heading.click());
}

/** Serve these chats, and run the app as the Mac app until `restore`. A null list is a failed read. */
function serveLocalApp(
  chats: unknown[],
  hosted: () => unknown[] | null = () => [],
  forked: unknown = null,
) {
  const real = globalThis.fetch;
  const env = window.__APP_ENV__;
  window.__APP_ENV__ = { apiUrl: "http://localhost:8000", appVersion: "0", localMode: true };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    if (!url.includes("/agent/conversations")) return new Response("null", { status: 404 });
    const body = url.endsWith("/fork") ? forked : url.includes("/local/hosted") ? hosted() : chats;
    return new Response(JSON.stringify(body), { status: body ? 200 : 500 });
  }) as typeof fetch;
  return () => {
    globalThis.fetch = real;
    window.__APP_ENV__ = env;
  };
}

void test("on the Mac, chats with no folder are under This computer, after the folders, and the stored key closes them", async () => {
  const restore = serveLocalApp([
    rawChat("a", "Loose chat"),
    rawChat("b", "Folder chat", { repo_provider: "local", repo_path: "/Users/me/ranker" }),
  ]);
  const view = await mount(true, { groupBy: "folder" });
  try {
    await settle();
    assert.deepEqual(groupNames(view.container), ["ranker", "This computer"]);
    await clickHeading(view.container, "This computer");
    assert.ok(!view.container.textContent!.includes("Loose chat"));
    assert.deepEqual(
      JSON.parse(window.localStorage.getItem("app.sidebar.chats.groups.collapsed") ?? "null"),
      ["none"],
    );
  } finally {
    view.unmount();
    restore();
  }
});

void test("on the Mac, a web chat with no folder is under Cloud, not under This computer", async () => {
  // The id has the prefix of a chat on the linked web account.
  const restore = serveLocalApp([rawChat("hosted:c", "Web chat"), rawChat("a", "Mac chat")]);
  const view = await mount(true, { groupBy: "folder" });
  try {
    await settle();
    assert.deepEqual(groupNames(view.container), ["This computer", "Cloud"]);
    await clickHeading(view.container, "This computer");
    assert.ok(!view.container.textContent!.includes("Mac chat"));
    assert.ok(view.container.textContent!.includes("Web chat"));
  } finally {
    view.unmount();
    restore();
  }
});

void test("on the Mac, closing This computer leaves Cloud open after a switch to Web, and back", async () => {
  const restore = serveLocalApp([rawChat("a", "Mac chat")], () => [rawChat("c", "Web chat")]);
  const view = await mount(true, { groupBy: "folder" }, undefined, "local");
  /** Pick a side in the header, and wait for its list. */
  const pickSide = async (side: "local" | "hosted", heading: string) => {
    await React.act(async () => writeResourcePick(side));
    for (let i = 0; i < 100 && groupNames(view.container)[0] !== heading; i += 1) await settle();
    assert.deepEqual(groupNames(view.container), [heading]);
  };
  try {
    await settle();
    await clickHeading(view.container, "This computer");
    assert.ok(!view.container.textContent!.includes("Mac chat"));
    await pickSide("hosted", "Cloud");
    assert.ok(view.container.textContent!.includes("Web chat"));
    await clickHeading(view.container, "Cloud");
    assert.ok(!view.container.textContent!.includes("Web chat"));
    await pickSide("local", "This computer");
    assert.ok(!view.container.textContent!.includes("Mac chat"));
    assert.deepEqual(
      JSON.parse(window.localStorage.getItem("app.sidebar.chats.groups.collapsed") ?? "null"),
      ["none", "none:cloud"],
    );
  } finally {
    view.unmount();
    restore();
  }
});

for (const groupBy of ["folder", "environment"]) {
  void test(`on the Mac, a forked web chat stays under Cloud while the list read fails, by ${groupBy}`, async () => {
    let reads = 0;
    const restore = serveLocalApp(
      [],
      () => ((reads += 1) === 1 ? [rawChat("c", "Web chat")] : null),
      rawChat("f1", "Forked chat"),
    );
    const view = await mount(true, { groupBy }, undefined, "hosted");
    try {
      await settle();
      assert.deepEqual(groupNames(view.container), ["Cloud"]);
      await clickFork(view.container);
      assert.ok(view.container.textContent!.includes("Forked chat"));
      assert.deepEqual(groupNames(view.container), ["Cloud"]);
    } finally {
      view.unmount();
      restore();
    }
  });
}

void test("in the web app, the stored closed groups still close Cloud", async () => {
  const server = serveChats(200);
  try {
    for (const [groupBy, key] of [
      ["folder", "none"],
      ["environment", "environment:local"],
    ] as const) {
      const view = await mount(true, { groupBy });
      try {
        await settle();
        await clickHeading(view.container, "Cloud");
        assert.deepEqual(
          JSON.parse(window.localStorage.getItem("app.sidebar.chats.groups.collapsed") ?? "null"),
          [key],
        );
      } finally {
        view.unmount();
      }
    }
  } finally {
    server.restore();
  }
});

void test("in the web app, Group by Environment does not say This computer", async () => {
  const server = serveChats(200);
  const view = await mount(true, { groupBy: "environment" });
  try {
    await settle();
    assert.deepEqual(groupNames(view.container), ["Cloud"]);
  } finally {
    view.unmount();
    server.restore();
  }
});

void test("in the web app, Group by Folder puts a chat with no folder under Cloud and keeps the choice", async () => {
  const server = serveChats(200);
  const view = await mount(true);
  try {
    await settle();
    await pickGroupBy(view.container, "Folder");
    assert.deepEqual(groupNames(view.container), ["Cloud"]);
    assert.ok(!view.container.textContent!.includes("This computer"));
    const stored = JSON.parse(window.localStorage.getItem("app.sidebar.chats.view") ?? "null");
    assert.equal(stored.groupBy, "folder");
  } finally {
    view.unmount();
    server.restore();
  }
});

void test("a group heading's menu collapses and expands the groups, and offers no move for one group", async () => {
  const server = serveChats(200);
  const view = await mount(true);
  try {
    await settle();
    await pickGroupBy(view.container, "Folder");
    assert.ok(view.container.textContent!.includes("Tune the prompt"));
    await groupAction(view.container, "Cloud", "Collapse all");
    assert.ok(!view.container.textContent!.includes("Tune the prompt"), view.container.innerHTML);
    await groupAction(view.container, "Cloud", "Expand all");
    assert.ok(view.container.textContent!.includes("Tune the prompt"), view.container.innerHTML);
    // A single group cannot move; the delete item counts the group's sessions.
    const heading = [...view.container.querySelectorAll<HTMLElement>("button[aria-expanded]")].find(
      (b) => b.textContent === "Cloud",
    )!;
    await React.act(async () => {
      heading.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, button: 2 }));
    });
    const labels = [...document.querySelectorAll('[role="menuitem"]')].map((el) => el.textContent);
    assert.ok(!labels.includes("Move up") && !labels.includes("Move down"), labels.join(", "));
    assert.ok(labels.includes("Delete all chats (1)"), labels.join(", "));
    await React.act(async () => {
      document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
  } finally {
    view.unmount();
    server.restore();
  }
});

/**
 * Mount the Optimizations section heading.
 *
 * Args:
 *   onViewChange: Called with the view the user picks.
 *   runView: The view the heading shows.
 */
async function mountRunsHeader(
  onViewChange: (next: typeof DEFAULT_RUN_VIEW) => void = () => {},
  runView = DEFAULT_RUN_VIEW,
) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <TooltipProvider>
          <RunsSectionHeader view={runView} onViewChange={onViewChange} open onToggle={() => {}} />
        </TooltipProvider>
      </LocaleProvider>,
    ),
  );
  return {
    container,
    unmount: () => {
      React.act(() => root.unmount());
      container.remove();
    },
  };
}

/** Right-click the Optimizations heading. */
async function rightClickRunsHeading(container: Element) {
  const heading = container.querySelector<HTMLElement>("button[aria-expanded]");
  assert.ok(heading, container.innerHTML);
  await React.act(async () => {
    heading.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, button: 2 }));
  });
}

void test("the Optimizations heading has its icon first", async () => {
  const view = await mountRunsHeader();
  try {
    const heading = view.container.querySelector<HTMLElement>("button[aria-expanded]");
    assert.equal(heading?.textContent, "Optimizations", view.container.innerHTML);
    // The icon comes before the name, so it sits at the start side in RTL too.
    // Compare tag names, not nodes: a failed node compare prints the whole DOM.
    assert.equal(heading?.firstElementChild?.tagName.toLowerCase(), "svg", heading?.outerHTML);
    assert.ok(view.container.querySelector('button[aria-label="Filter and sort"]'));
    assert.ok(view.container.querySelector('button[aria-label="New optimization"]'));
  } finally {
    view.unmount();
  }
});

void test("a slow first read of the chats shows its progress (SKY-1760)", async () => {
  const real = globalThis.fetch;
  const waiting: Array<() => void> = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    if (!String(input).includes("/agent/conversations")) return new Response("null", { status: 404 });
    await new Promise<void>((resolve) => waiting.push(resolve));
    return new Response(JSON.stringify([rawChat("a", "Tune the prompt", null)]), { status: 200 });
  }) as typeof fetch;
  let now = performance.now();
  mock.method(performance, "now", () => now);
  const view = await mount(true);
  try {
    assert.equal(view.container.querySelectorAll('[role="progressbar"]').length, 0);
    now += 6000;
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 1100)));
    assert.equal(view.container.querySelectorAll('[role="progressbar"]').length, 1);
    for (const answer of waiting.splice(0)) answer();
    await settle();
    assert.equal(view.container.querySelectorAll('[role="progressbar"]').length, 0);
    assert.match(view.container.textContent ?? "", /Tune the prompt/);
  } finally {
    view.unmount();
    mock.restoreAll();
    globalThis.fetch = real;
  }
});

void test("an empty Chats list draws the shared sidebar empty state, the same as the Optimizations one", async () => {
  const real = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("/agent/conversations")
      ? new Response("[]", { status: 200 })
      : new Response("null", { status: 404 })) as typeof fetch;
  const view = await mount(true);
  const expected = document.createElement("div");
  const root = createRoot(expected);
  try {
    await settle();
    await React.act(async () =>
      root.render(<SidebarListEmpty icon={ChatsCircle} title="No chats yet" />),
    );
    // The chat list's empty state is the first child of the right-click area.
    const empty = view.container.firstElementChild?.firstElementChild;
    assert.equal(empty?.outerHTML, expected.firstElementChild?.outerHTML, view.container.innerHTML);
    // The empty Chats list offers no filter button, as the empty Optimizations list does not.
    assert.equal(view.container.querySelector('button[aria-label="Filter this group"]'), null);
  } finally {
    React.act(() => root.unmount());
    view.unmount();
    globalThis.fetch = real;
  }
});

void test("every row of the Chats view menu starts with an icon", async () => {
  const server = serveChats(200);
  const view = await mount(true);
  try {
    await settle();
    // Group by Folder gives the list a heading with a right-click menu and a filter button.
    await pickGroupBy(view.container, "Folder");
    const heading = view.container.querySelector<HTMLElement>("button[aria-expanded]");
    assert.ok(heading, view.container.innerHTML);
    await React.act(async () => {
      heading.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, button: 2 }));
    });
    const seen = new Set<string>();
    for (const name of ["Group by", "Sort by", "Last activity", "Show"]) {
      await React.act(async () => menuItem(name).click());
      for (const item of document.querySelectorAll<HTMLElement>('[role="menuitem"]')) {
        const icon = item.firstElementChild;
        assert.equal(icon?.tagName.toLowerCase(), "svg", `${item.textContent}: no icon`);
        seen.add(item.textContent!.trim());
      }
    }
    for (const label of [
      "Name",
      "Manual",
      "Ascending",
      "Descending",
      "Unread",
      "Reset to defaults",
    ]) {
      assert.ok(
        [...seen].some((text) => text.startsWith(label)),
        `${label} not seen in ${[...seen].join(", ")}`,
      );
    }
  } finally {
    await React.act(async () => {
      document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    view.unmount();
    server.restore();
  }
});

void test("every row of the Optimizations filter and sort menu starts with an icon", async () => {
  const picked: Array<typeof DEFAULT_RUN_VIEW> = [];
  const view = await mountRunsHeader((next) => picked.push(next), {
    ...DEFAULT_RUN_VIEW,
    sort: "name",
    direction: "asc",
  });
  try {
    assert.ok(view.container.querySelector('button[aria-label="Filter and sort"]'));
    await rightClickRunsHeading(view.container);
    const submenus = ["Group by", "Sort by", "Last activity", "Owner", "Status", "Schedule"];
    const seen = new Set<string>();
    for (const name of submenus) {
      await React.act(async () => menuItem(name).click());
      for (const item of document.querySelectorAll<HTMLElement>('[role="menuitem"]')) {
        const icon = item.firstElementChild;
        assert.equal(icon?.tagName.toLowerCase(), "svg", `${item.textContent}: no icon`);
        assert.ok(icon.classList.contains("size-4"), `${item.textContent}: ${icon.outerHTML}`);
        seen.add(item.textContent!.trim());
      }
    }
    // Each group's choices were open, so their rows were checked too.
    for (const label of [
      "By project",
      "Name",
      "Ascending",
      "Descending",
      "Mine",
      "Shared with me",
      "Running",
      "Stopped or failed",
      "One-off runs",
      "Reset to defaults",
    ]) {
      assert.ok(
        [...seen].some((text) => text.startsWith(label)),
        `${label} not seen in ${[...seen].join(", ")}`,
      );
    }
    await React.act(async () => menuItem("Status").click());
    await React.act(async () => menuItem("Running").click());
    assert.equal(picked.at(-1)?.status, "active");
  } finally {
    await React.act(async () => {
      document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    view.unmount();
  }
});

/** Close the open menu. */
async function closeMenu() {
  await React.act(async () => {
    document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  });
}

void test("a date sort of the Optimizations offers no direction: the server pages newest first", async () => {
  const view = await mountRunsHeader();
  try {
    await rightClickRunsHeading(view.container);
    await React.act(async () => menuItem("Sort by").click());
    const labels = [...document.querySelectorAll('[role="menuitem"]')].map((el) => el.textContent);
    assert.ok(labels.includes("Name"), labels.join(", "));
    assert.ok(!labels.includes("Ascending") && !labels.includes("Descending"), labels.join(", "));
  } finally {
    await closeMenu();
    view.unmount();
  }
});

void test("New optimization in the Optimizations heading opens /submit while the agent is on", async (t) => {
  t.after(() => delete process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT);
  process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "1";
  const view = await mountRunsHeader();
  try {
    pushes.length = 0;
    const button = view.container.querySelector<HTMLElement>(
      'button[aria-label="New optimization"]',
    );
    assert.ok(button, view.container.innerHTML);
    await React.act(async () => button.click());
    assert.deepEqual(pushes, ["/submit"]);
  } finally {
    view.unmount();
  }
});

for (const empty of [false, true]) {
  void test(`the Chats view menu opens by right-click and by keyboard with no groups and ${empty ? "an empty" : "a filled"} list`, async () => {
    const server = serveChats(200);
    if (empty)
      globalThis.fetch = (async (input: RequestInfo | URL) =>
        String(input).includes("/agent/conversations")
          ? new Response("[]", { status: 200 })
          : new Response("null", { status: 404 })) as typeof fetch;
    const view = await mount(true, { groupBy: "none" });
    try {
      await settle();
      const area = view.container.querySelector<HTMLElement>('[role="group"][aria-label="Chats"]');
      assert.ok(area, view.container.innerHTML);
      assert.equal(area.tabIndex, 0);
      const opens = [
        new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, button: 2 }),
        ...[{ key: "F10", shiftKey: true }, { key: "ContextMenu" }].map(
          (init) =>
            new window.KeyboardEvent("keydown", { ...init, bubbles: true, cancelable: true }),
        ),
      ];
      for (const event of opens) {
        await React.act(async () => void area.dispatchEvent(event));
        menuItem("Group by");
        await closeMenu();
        assert.equal(document.querySelectorAll('[role="menuitem"]').length, 0);
      }
      if (!empty) {
        // The key on a row is the row's own: the view menu stays closed.
        const row = area.querySelector<HTMLElement>("li button")!;
        await React.act(async () => {
          row.dispatchEvent(
            new window.KeyboardEvent("keydown", { key: "F10", shiftKey: true, bubbles: true }),
          );
        });
        assert.equal(document.querySelectorAll('[role="menuitem"]').length, 0);
      }
    } finally {
      await closeMenu();
      view.unmount();
      server.restore();
    }
  });
}

void test("a date label opens the Chats view menu", async () => {
  const server = serveChats(200);
  const view = await mount(true);
  try {
    await settle();
    const label = [...view.container.querySelectorAll<HTMLElement>("div")].find(
      (el) => el.textContent === "Today",
    );
    assert.ok(label, view.container.innerHTML);
    await React.act(async () => {
      label.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, button: 2 }));
    });
    menuItem("Group by");
  } finally {
    await closeMenu();
    view.unmount();
    server.restore();
  }
});

void test("a view that hides every chat says so, and does not say that no chat exists", async () => {
  const server = serveChats(200);
  const real = globalThis.fetch;
  // The chat is old and read.
  const old = { ...rawChat("a", "Old"), updated_at: "2026-01-01T00:00:00Z", last_seen_at: NOW };
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("/agent/conversations")
      ? new Response(JSON.stringify([old]), { status: 200 })
      : new Response("null", { status: 404 })) as typeof fetch;
  try {
    for (const [stored, text] of [
      [{ groupBy: "none", activity: "7" }, "No chats match these filters"],
      [{ groupBy: "none", filter: "unread" }, "No unread chats"],
      [{ groupBy: "none", filter: "unread", activity: "7" }, "No chats match these filters"],
    ] as const) {
      const view = await mount(true, stored);
      try {
        await settle();
        assert.equal(view.container.textContent, text);
      } finally {
        view.unmount();
      }
    }
  } finally {
    globalThis.fetch = real;
    server.restore();
  }
});

void test("a failed delete of a group's chats shows how many stay", async () => {
  const server = serveChats(200);
  const answer = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) =>
    init?.method === "DELETE"
      ? new Response("null", { status: 500 })
      : answer(input, init)) as typeof fetch;
  const errors: string[] = [];
  const realError = toast.error;
  toast.error = ((content: string) => {
    errors.push(content);
    return "";
  }) as typeof toast.error;
  const view = await mount(true, { groupBy: "folder" });
  try {
    await settle();
    await groupAction(view.container, "Cloud", "Delete all chats (1)");
    const confirm = [
      ...document.querySelectorAll<HTMLElement>(
        '[role="dialog"] button, [role="alertdialog"] button',
      ),
    ].find((b) => b.textContent?.startsWith("Delete"));
    assert.ok(confirm, document.body.innerHTML);
    await React.act(async () => confirm.click());
    await settle();
    assert.deepEqual(errors, ["Chats not deleted: 1"]);
    assert.ok(view.container.textContent!.includes("Tune the prompt"), view.container.innerHTML);
  } finally {
    view.unmount();
    toast.error = realError;
    server.restore();
  }
});

/** Open the menu of a focused group heading with Shift+F10, then with the menu key. */
async function assertHeadingMenuOpensByKey(heading: HTMLElement, item: string) {
  await React.act(async () => heading.focus());
  assert.ok(document.activeElement === heading, heading.outerHTML);
  for (const init of [{ key: "F10", shiftKey: true }, { key: "ContextMenu" }]) {
    await React.act(async () => {
      heading.dispatchEvent(
        new window.KeyboardEvent("keydown", { ...init, bubbles: true, cancelable: true }),
      );
    });
    menuItem(item);
    await closeMenu();
    assert.equal(document.querySelectorAll('[role="menuitem"]').length, 0);
  }
}

void test("a chat group heading opens its own menu by keyboard", async () => {
  const server = serveChats(200);
  const view = await mount(true, { groupBy: "folder" });
  try {
    await settle();
    const heading = [...view.container.querySelectorAll<HTMLElement>("button[aria-expanded]")].find(
      (b) => b.textContent === "Cloud",
    );
    assert.ok(heading, view.container.innerHTML);
    await assertHeadingMenuOpensByKey(heading, "Delete all chats (1)");
  } finally {
    await closeMenu();
    view.unmount();
    server.restore();
  }
});

void test("the Optimizations heading opens its menu by keyboard", async () => {
  const view = await mountRunsHeader();
  try {
    const heading = view.container.querySelector<HTMLElement>("button[aria-expanded]");
    assert.ok(heading, view.container.innerHTML);
    await assertHeadingMenuOpensByKey(heading, "Sort by");
  } finally {
    await closeMenu();
    view.unmount();
  }
});

void test("a chat stays, dimmed, until the server confirms its delete, and a refusal says so", async () => {
  const server = serveChats(200);
  const real = globalThis.fetch;
  let answer: (response: Response) => void = () => {};
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "DELETE") return new Promise<Response>((resolve) => (answer = resolve));
    return String(input).includes("/agent/conversations")
      ? new Response(JSON.stringify([rawChat("slow", "Slow chat")]), { status: 200 })
      : new Response("null", { status: 404 });
  }) as typeof fetch;
  const errors: string[] = [];
  const realError = toast.error;
  toast.error = ((content: string) => {
    errors.push(content);
    return "";
  }) as typeof toast.error;
  const view = await mount(true, { groupBy: "none" });
  const row = () => view.container.querySelector<HTMLElement>("[inert]");
  const remove = async () => {
    await rightClick(view.container.querySelector("li button")!);
    const item = [...rowMenus().at(-1)!.querySelectorAll<HTMLElement>("button")].find(
      (el) => el.textContent === "Delete",
    );
    await React.act(async () => item!.click());
    const confirm = [
      ...document.querySelectorAll<HTMLElement>(
        '[role="dialog"] button, [role="alertdialog"] button',
      ),
    ].find((b) => b.textContent?.startsWith("Delete"));
    assert.ok(confirm, document.body.innerHTML);
    await React.act(async () => confirm.click());
    await settle();
  };
  try {
    await settle();
    await remove();
    assert.ok(row()?.textContent?.includes("Slow chat"), view.container.innerHTML);
    await React.act(async () => answer(new Response("null", { status: 500 })));
    await settle();
    assert.equal(row(), null);
    assert.ok(view.container.textContent!.includes("Slow chat"));
    assert.deepEqual(errors, ["Couldn't delete the chat. Try again."]);
    await remove();
    await React.act(async () => answer(new Response(null, { status: 204 })));
    await settle();
    // The list read after it still has the chat, as a read from before the delete does.
    assert.equal(view.container.textContent!.includes("Slow chat"), false);
  } finally {
    toast.error = realError;
    view.unmount();
    globalThis.fetch = real;
    server.restore();
  }
});

void test("the group delete dialog names only the shown chats, and deletes only them", async () => {
  const server = serveChats(200);
  const old = { ...rawChat("b", "Old"), updated_at: "2026-01-01T00:00:00Z", last_seen_at: NOW };
  const deleted: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === "DELETE") {
      deleted.push(url.split("/").at(-1)!);
      return new Response(null, { status: 204 });
    }
    return url.includes("/agent/conversations")
      ? new Response(JSON.stringify([rawChat("shown", "New"), old]), { status: 200 })
      : new Response("null", { status: 404 });
  }) as typeof fetch;
  // The activity filter hides the old chat of the same group.
  const view = await mount(true, { groupBy: "folder", activity: "7" });
  try {
    await settle();
    await groupAction(view.container, "Cloud", "Delete all chats (1)");
    const dialog = document.querySelector<HTMLElement>('[role="dialog"], [role="alertdialog"]');
    assert.ok(dialog, document.body.innerHTML);
    assert.ok(
      dialog.textContent!.includes("Delete the chats shown in this group (1)?"),
      dialog.textContent!,
    );
    assert.ok(
      dialog.textContent!.includes("This deletes only the chats shown in this group"),
      dialog.textContent!,
    );
    const confirm = [...dialog.querySelectorAll<HTMLElement>("button")].find((b) =>
      b.textContent?.startsWith("Delete"),
    );
    assert.ok(confirm, dialog.innerHTML);
    await React.act(async () => confirm.click());
    await settle();
    assert.deepEqual(deleted, ["shown"]);
  } finally {
    view.unmount();
    server.restore();
  }
});

void test("a moved group is not the default view, and Reset puts the groups back in order", async () => {
  const server = serveChats(200);
  const view = await mount(true, undefined, ["folder:/tmp/a"]);
  try {
    await settle();
    const area = view.container.querySelector<HTMLElement>('[role="group"][aria-label="Chats"]')!;
    await React.act(async () => {
      area.dispatchEvent(new window.MouseEvent("contextmenu", { bubbles: true, button: 2 }));
    });
    await React.act(async () => menuItem("Reset to defaults").click());
    assert.equal(window.localStorage.getItem(GROUP_ORDER_KEY), "[]");
  } finally {
    view.unmount();
    server.restore();
  }
});

/** Hold a finger on `el` for longer than the 700 ms long press; `native` adds the browser's own contextmenu. */
async function longPress(el: Element, native: boolean) {
  const touch = (type: string) => {
    const event = new window.MouseEvent(type, { bubbles: true, cancelable: true });
    Object.defineProperty(event, "pointerType", { value: "touch" });
    return event;
  };
  // The trigger's timer is on jsdom's window, which node's mock timers do not reach.
  const { setTimeout: realSet, clearTimeout: realClear } = window;
  mock.timers.enable({ apis: ["setTimeout"] });
  Object.assign(window, { setTimeout, clearTimeout });
  try {
    await React.act(async () => void el.dispatchEvent(touch("pointerdown")));
    await React.act(async () => mock.timers.tick(500));
    if (native) await React.act(async () => void el.dispatchEvent(touch("contextmenu")));
    await React.act(async () => mock.timers.tick(400));
    await React.act(async () => void el.dispatchEvent(touch("pointerup")));
  } finally {
    Object.assign(window, { setTimeout: realSet, clearTimeout: realClear });
    mock.timers.reset();
  }
}

/** Right-click `el`. Returns true when the browser still shows its own menu. */
async function rightClick(el: Element) {
  let native = false;
  await React.act(async () => {
    native = el.dispatchEvent(
      new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, button: 2 }),
    );
  });
  return native;
}

const openMenus = () => document.querySelectorAll('[role="menu"]').length;

/** Open a Radix dropdown menu from its button. */
async function openDropdown(button: Element) {
  await React.act(async () => {
    button.dispatchEvent(new window.MouseEvent("pointerdown", { bubbles: true, button: 0 }));
  });
}

/** Click the button with `label` in an open row menu or dialog. */
async function clickButton(label: string) {
  const button = [...document.querySelectorAll("button")].find((b) => b.textContent === label);
  assert.ok(button, `no "${label}" button`);
  await React.act(async () => button.click());
}

/** Count the open menus that hold a "Group by" item: the view menu and a group heading's menu. */
const viewMenus = () =>
  [...document.querySelectorAll('[role="menu"]')].filter((el) =>
    el.textContent?.includes("Group by"),
  ).length;

void test("a long press on a group heading, or in its menu, opens only that heading's menu", async () => {
  for (const native of [false, true]) {
    const server = serveChats(200);
    const view = await mount(true, { groupBy: "folder" });
    try {
      await settle();
      await longPress(view.container.querySelector("button[aria-expanded]")!, native);
      assert.equal(viewMenus(), 1);
      assert.ok(menuItem("New"));
      await longPress(menuItem("Collapse all"), false);
      assert.equal(viewMenus(), 1);
    } finally {
      await closeMenu();
      view.unmount();
      server.restore();
    }
  }
});

void test("a long press on a chat row does not open the Chats view menu, in both row kinds", async () => {
  for (const sort of ["updatedAt", "manual"]) {
    for (const native of [false, true]) {
      const server = serveChats(200);
      const view = await mount(true, { groupBy: "none", sort });
      try {
        await settle();
        await longPress(view.container.querySelector("li button")!, native);
        assert.equal(viewMenus(), 0);
        const rename = [...document.querySelectorAll("button")].filter(
          (b) => b.textContent === "Rename chat",
        );
        assert.equal(rename.length, native ? 1 : 0);
      } finally {
        view.unmount();
        server.restore();
      }
    }
  }
});

void test("a long press on the list around the rows still opens the Chats view menu", async () => {
  const server = serveChats(200);
  const view = await mount(true);
  try {
    await settle();
    await longPress(view.container.querySelector('[role="group"][aria-label="Chats"]')!, false);
    assert.equal(viewMenus(), 1);
  } finally {
    await closeMenu();
    view.unmount();
    server.restore();
  }
});

void test("a press in a heading's filter menu does not open the heading's menu", async () => {
  const check = async (container: Element, item: string) => {
    await openDropdown(container.querySelector('button[aria-haspopup="menu"]')!);
    assert.equal(openMenus(), 1);
    await longPress(menuItem(item), false);
    assert.equal(openMenus(), 1);
    assert.equal(await rightClick(menuItem(item)), true);
    assert.equal(openMenus(), 1);
    await closeMenu();
  };
  const server = serveChats(200);
  const view = await mount(true, { groupBy: "folder" });
  try {
    await settle();
    await check(view.container, "All chats");
  } finally {
    view.unmount();
    server.restore();
  }
  const runs = await mountRunsHeader();
  try {
    await check(runs.container, "Status");
  } finally {
    runs.unmount();
  }
});

void test("a right-click in a heading's menu does not open the Chats view menu", async () => {
  const server = serveChats(200);
  const view = await mount(true, { groupBy: "folder" });
  try {
    await settle();
    await rightClick(view.container.querySelector("button[aria-expanded]")!);
    assert.equal(openMenus(), 1);
    assert.equal(await rightClick(menuItem("Collapse all")), true);
    assert.equal(openMenus(), 1);
  } finally {
    await closeMenu();
    view.unmount();
    server.restore();
  }
});

void test("a press in a row's menu, delete dialog or rename field does not open the Chats view menu", async () => {
  const server = serveChats(200);
  const view = await mount(true, { groupBy: "none" });
  const openRowMenu = () => rightClick(view.container.querySelector("li button")!);
  // Each press must open no menu and leave the browser's own menu, which has Paste.
  const check = async (el: Element | null) => {
    assert.ok(el);
    assert.equal(await rightClick(el), true);
    assert.equal(openMenus(), 0);
    await longPress(el, false);
    assert.equal(openMenus(), 0);
  };
  try {
    await settle();
    await openRowMenu();
    await check(
      [...document.querySelectorAll("button")].find((b) => b.textContent === "Rename chat") ?? null,
    );
    await clickButton("Rename chat");
    await check(view.container.querySelector('input[aria-label="Rename chat"]'));
    await React.act(async () => {
      view.container
        .querySelector('input[aria-label="Rename chat"]')!
        .dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    await openRowMenu();
    await clickButton("Delete");
    await check(document.querySelector('[role="dialog"]'));
    await clickButton("Cancel");
  } finally {
    view.unmount();
    server.restore();
  }
});

/** Mount one optimization row. */
async function mountJobRow(source: "local" | "hosted" = "local") {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const job = {
    optimization_id: "run-1",
    name: "Run one",
    status: "success",
    created_at: NOW,
    source,
  } as unknown as React.ComponentProps<typeof JobRow>["job"];
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <TooltipProvider>
          <SessionProvider session={null}>
            <JobRow
              job={job}
              isShared={false}
              isActive={false}
              onDelete={() => {}}
              onRefresh={() => {}}
            />
          </SessionProvider>
        </TooltipProvider>
      </LocaleProvider>,
    ),
  );
  return {
    container,
    unmount: () => {
      React.act(() => root.unmount());
      container.remove();
    },
  };
}

/** Mount a chat row, then an optimization row, and run `check` on each one's main part and dots button. */
async function eachRowKind(check: (main: Element, dots: () => Element) => Promise<void>) {
  const server = serveChats(200);
  const chats = await mount(true, { groupBy: "none" });
  const dotsIn = (container: Element) => () =>
    container.querySelector('button[aria-haspopup="dialog"]')!;
  try {
    await settle();
    await check(chats.container.querySelector("li button")!, dotsIn(chats.container));
  } finally {
    chats.unmount();
    server.restore();
  }
  const run = await mountJobRow();
  try {
    await check(run.container.querySelector("a")!, dotsIn(run.container));
  } finally {
    run.unmount();
  }
}

/** The open or closing row menus. */
const rowMenus = () => [
  ...document.querySelectorAll<HTMLElement>("[data-radix-popper-content-wrapper] > .bui-menu"),
];

/** Close the row menu; the dots button that gets the focus back shows no tooltip over the list. */
async function closeRowMenu() {
  await closeMenu();
  assert.equal(rowMenus().length, 0);
  await React.act(async () => new Promise((resolve) => setTimeout(resolve, 0)));
  assert.equal(document.querySelectorAll('[role="tooltip"]').length, 0);
}

void test("a right-click on a row or its dots button opens the row's menu, and not one in that menu", async () => {
  await eachRowKind(async (main, dots) => {
    for (const target of [() => main, dots]) {
      assert.equal(await rightClick(target()), false);
      assert.equal(rowMenus().length, 1);
      assert.equal(openMenus(), 0);
      const item = rowMenus()[0]!.querySelector("button")!;
      assert.equal(await rightClick(item), true);
      assert.equal(openMenus(), 0);
      await closeRowMenu();
    }
  });
});

void test("a hosted run has no row menu, so a right-click keeps the browser's own", async () => {
  const run = await mountJobRow("hosted");
  try {
    assert.equal(await rightClick(run.container.querySelector("a")!), true);
    assert.equal(rowMenus().length, 0);
  } finally {
    run.unmount();
  }
});

void test("a row menu opened at the pointer stays there while it closes, and the dots button opens it at the button", async () => {
  const proto = window.HTMLElement.prototype;
  const realRect = proto.getBoundingClientRect;
  const realStyle = globalThis.getComputedStyle;
  // jsdom has no layout: give the page a size, the dots button a place, and the menu its
  // closing animation.
  const page = document.documentElement;
  Object.defineProperties(page, {
    clientWidth: { configurable: true, value: 1200 },
    clientHeight: { configurable: true, value: 800 },
  });
  proto.getBoundingClientRect = function (this: HTMLElement) {
    return this.getAttribute("aria-haspopup") === "dialog"
      ? new DOMRect(230, 100, 24, 24)
      : new DOMRect();
  };
  let animate = true;
  globalThis.getComputedStyle = ((el: Element, pseudo?: string | null) => {
    const style = realStyle(el, pseudo);
    if (animate && el.classList.contains("bui-menu"))
      Object.defineProperty(style, "animationName", {
        configurable: true,
        get: () => `menu-${el.getAttribute("data-state")}`,
      });
    return style;
  }) as typeof getComputedStyle;
  const place = async () => {
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    const menu = rowMenus()[0];
    return menu && `${menu.dataset.state} ${menu.parentElement!.style.transform}`;
  };
  try {
    await eachRowKind(async (main, dots) => {
      const click = () => React.act(async () => (dots() as HTMLElement).click());
      const openAtPointer = () =>
        React.act(async () => {
          main.dispatchEvent(
            new window.MouseEvent("contextmenu", {
              bubbles: true,
              cancelable: true,
              clientX: 60,
              clientY: 110,
            }),
          );
        });
      for (const close of [closeMenu, click]) {
        animate = true;
        await openAtPointer();
        const atPointer = await place();
        assert.match(atPointer ?? "", /^open translate/);
        await close();
        assert.equal(await place(), atPointer!.replace("open", "closed"));
        // Enter and Space on the button send the same click.
        await click();
        const atButton = await place();
        assert.match(atButton ?? "", /^open translate/);
        assert.notEqual(atButton, atPointer);
        animate = false;
        await closeRowMenu();
        await click();
        assert.equal(await place(), atButton);
        await closeRowMenu();
      }
    });
  } finally {
    proto.getBoundingClientRect = realRect;
    globalThis.getComputedStyle = realStyle;
    Reflect.deleteProperty(page, "clientWidth");
    Reflect.deleteProperty(page, "clientHeight");
  }
});

void test("the bones of group headings get no extra space above them, and date bones keep it", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = () => new Promise<Response>(() => {});
  try {
    for (const heading of ["group", "date"] as const) {
      rememberLayout("sidebar:chats", { heading, groups: [2] });
      const view = await mount(true);
      try {
        const list = view.container.querySelector('[role="group"][aria-label="Chats"]')!;
        assert.ok(list.querySelector(".react-loading-skeleton"), heading);
        assert.equal(list.firstElementChild!.classList.contains("pt-2"), heading === "date");
      } finally {
        view.unmount();
      }
    }
  } finally {
    globalThis.fetch = realFetch;
  }
});

void test("the chat list keeps free space under its rows for a long press", async () => {
  const server = serveChats(200);
  const view = await mount(true, { groupBy: "none" });
  try {
    await settle();
    const list = view.container.querySelector('[role="group"][aria-label="Chats"]')!;
    assert.ok(list.classList.contains("pb-12"));
  } finally {
    view.unmount();
    server.restore();
  }
});

void test("a moved group leaves the stored groups that are not on view in their places", async () => {
  const server = serveChats(200);
  // An earlier test read chat "a", so these chats have their own ids.
  const chats = [rawChat("new", "New"), { ...rawChat("read", "Read"), last_seen_at: NOW }];
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("/agent/conversations")
      ? new Response(JSON.stringify(chats), { status: 200 })
      : new Response("null", { status: 404 })) as typeof fetch;
  const keys = (...names: string[]) => names.map((name) => `status:${name}`);
  const stored = keys("waiting", "unread", "done", "working");
  const view = await mount(true, { groupBy: "status" }, stored);
  try {
    await settle();
    await groupAction(view.container, "Done", "Move up");
    assert.deepEqual(
      JSON.parse(window.localStorage.getItem(GROUP_ORDER_KEY)!),
      keys("waiting", "done", "unread", "working"),
    );
    // Another window moved "working" to the front, and this window did not hear of it yet.
    window.localStorage.setItem(
      GROUP_ORDER_KEY,
      JSON.stringify(keys("working", "waiting", "done", "unread")),
    );
    await groupAction(view.container, "Done", "Move down");
    assert.deepEqual(
      JSON.parse(window.localStorage.getItem(GROUP_ORDER_KEY)!),
      keys("working", "waiting", "unread", "done"),
    );
  } finally {
    view.unmount();
    server.restore();
  }
});

void test("a move goes next to the chat of its group, past the chats of other groups, hidden chats and web chats", async () => {
  const chat = (id: string, folder: string) =>
    rawChat(id, `Chat ${id}`, { repo_provider: "local", repo_path: `/tmp/${folder}` });
  // "old" is not in the list, and "web" has no folder.
  const stored = ["a1", "x1", "old", "a2", "web", "x2", "a3", "a4"];
  const restore = serveLocalApp([
    ...["a1", "a2", "a3", "a4"].map((id) => chat(id, "ranker")),
    ...["x1", "x2"].map((id) => chat(id, "widgets")),
    rawChat("hosted:web", "Chat web"),
  ]);
  const view = await mount(true, { groupBy: "folder", sort: "manual" });
  const row = (id: string) =>
    [...view.container.querySelectorAll("li")].find((li) => li.textContent!.includes(`Chat ${id}`))!;
  const shown = () =>
    [...view.container.querySelectorAll("li")].map((li) => /Chat (\w+)/.exec(li.textContent!)![1]!);
  const order = async (ids: string[]) => {
    window.localStorage.setItem(CHAT_ORDER_KEY, JSON.stringify(ids));
    await React.act(
      async () => void window.dispatchEvent(new window.StorageEvent("storage", { key: CHAT_ORDER_KEY })),
    );
  };
  const press = (id: string, key: string) =>
    React.act(async () => {
      row(id)
        .querySelector("button")!
        .dispatchEvent(new window.KeyboardEvent("keydown", { key, altKey: true, bubbles: true }));
    });
  /** Drag a row to the place of another one. jsdom has no layout: each row is 30px high. */
  const drag = async (id: string, to: string) => {
    const rows = [...view.container.querySelectorAll("li")];
    const box = window.Element.prototype.getBoundingClientRect;
    window.Element.prototype.getBoundingClientRect = function (this: Element) {
      const index = [...view.container.querySelectorAll("li")].indexOf(this as HTMLLIElement);
      return new window.DOMRect(0, Math.max(index, 0) * 30, 200, index < 0 ? 600 : 30);
    };
    const point = (type: string, target: EventTarget, y: number) =>
      React.act(async () => {
        const event = new window.MouseEvent(type, { bubbles: true, button: 0, clientX: 5, clientY: y });
        Object.assign(event, { isPrimary: true, pointerId: 1, pointerType: "mouse" });
        target.dispatchEvent(event);
        await new Promise((done) => setTimeout(done, 40));
      });
    const from = rows.indexOf(row(id)) * 30 + 15;
    const end = rows.indexOf(row(to)) * 30 + 15;
    try {
      await point("pointerdown", row(id).querySelector("button")!, from);
      for (let y = from; y !== end; y += Math.sign(end - from) * 5) await point("pointermove", window, y);
      await point("pointermove", window, end + Math.sign(end - from) * 5);
      await point("pointerup", window, end);
    } finally {
      window.Element.prototype.getBoundingClientRect = box;
    }
  };
  const moves: Array<[move: () => Promise<void>, group: string[], stored: string[]]> = [
    [() => press("a1", "ArrowDown"), ["a2", "a1", "a3", "a4"], ["x1", "old", "a2", "a1", "web", "x2", "a3", "a4"]],
    [() => press("a2", "ArrowUp"), ["a2", "a1", "a3", "a4"], ["a2", "a1", "x1", "old", "web", "x2", "a3", "a4"]],
    [() => press("a3", "ArrowUp"), ["a1", "a3", "a2", "a4"], ["a1", "a3", "x1", "old", "a2", "web", "x2", "a4"]],
    [() => press("a2", "ArrowDown"), ["a1", "a3", "a2", "a4"], ["a1", "x1", "old", "web", "x2", "a3", "a2", "a4"]],
    [() => drag("a1", "a4"), ["a2", "a3", "a4", "a1"], ["x1", "old", "a2", "web", "x2", "a3", "a4", "a1"]],
    [() => drag("a4", "a1"), ["a4", "a1", "a2", "a3"], ["a4", "a1", "x1", "old", "a2", "web", "x2", "a3"]],
  ];
  const named = (ids: string[]) => ids.map((id) => (id === "web" ? "hosted:web" : id));
  try {
    await settle();
    for (const [move, group, after] of moves) {
      await order(named(stored));
      assert.deepEqual(shown().filter((id) => id.startsWith("a")), ["a1", "a2", "a3", "a4"]);
      await move();
      assert.deepEqual(shown().filter((id) => id.startsWith("a")), group);
      assert.deepEqual(shown().filter((id) => id.startsWith("x")), ["x1", "x2"]);
      assert.deepEqual(JSON.parse(window.localStorage.getItem(CHAT_ORDER_KEY)!), named(after));
    }
  } finally {
    view.unmount();
    restore();
  }
});

void test("a moved group goes past the hidden groups, and a sort from A to Z takes all groups on view", async () => {
  const chat = (id: string, folder: string, updated: string) => ({
    ...rawChat(id, `In ${folder}`, { repo_provider: "local", repo_path: `/tmp/${folder}` }),
    updated_at: updated,
  });
  const restore = serveLocalApp([
    chat("a", "ranker", "2026-03-01T00:00:00Z"),
    chat("b", "widgets", "2026-02-01T00:00:00Z"),
    chat("c", "apples", "2026-01-01T00:00:00Z"),
  ]);
  const view = await mount(true, { groupBy: "folder" });
  const order = async (ids: string[]) => {
    window.localStorage.setItem(GROUP_ORDER_KEY, JSON.stringify(ids));
    await React.act(
      async () => void window.dispatchEvent(new window.StorageEvent("storage", { key: GROUP_ORDER_KEY })),
    );
  };
  try {
    await settle();
    // The keys of the groups, as a first move stores them.
    await groupAction(view.container, "ranker", "Move down");
    const [widgets, ranker, apples] = JSON.parse(window.localStorage.getItem(GROUP_ORDER_KEY)!) as string[];
    const stored = [ranker!, "hidden", widgets!, apples!];
    await order(stored);
    await groupAction(view.container, "ranker", "Move down");
    assert.deepEqual(groupNames(view.container), ["widgets", "ranker", "apples"]);
    await order(stored);
    await groupAction(view.container, "widgets", "Move up");
    assert.deepEqual(groupNames(view.container), ["widgets", "ranker", "apples"]);
    await order(stored);
    await groupAction(view.container, "widgets", "Sort A to Z");
    assert.deepEqual(groupNames(view.container), ["apples", "ranker", "widgets"]);
    // A move by hand ends an order by date, and the other groups stay as they show.
    await order([apples!, widgets!, ranker!]);
    await React.act(async () => setDevicePrefs({ sidebarGroupOrder: "updated" }));
    assert.deepEqual(groupNames(view.container), ["ranker", "widgets", "apples"]);
    await groupAction(view.container, "ranker", "Move down");
    assert.deepEqual(groupNames(view.container), ["widgets", "ranker", "apples"]);
  } finally {
    await React.act(async () => setDevicePrefs({ sidebarGroupOrder: "manual" }));
    view.unmount();
    restore();
  }
});

void test("the folder groups follow the order from Settings, and a move by hand ends an order by date", async () => {
  const chat = (id: string, folder: string, created: string, updated: string) => ({
    ...rawChat(id, `In ${folder}`, { repo_provider: "local", repo_path: `/tmp/${folder}` }),
    created_at: created,
    updated_at: updated,
  });
  const restore = serveLocalApp([
    chat("a", "ranker", "2026-01-01T00:00:00Z", "2026-03-01T00:00:00Z"),
    chat("b", "widgets", "2026-02-01T00:00:00Z", "2026-02-02T00:00:00Z"),
  ]);
  const view = await mount(true, { groupBy: "folder" }, ["folder:/tmp/widgets", "local:/tmp/widgets"]);
  try {
    await settle();
    await React.act(async () => setDevicePrefs({ sidebarGroupOrder: "updated" }));
    assert.deepEqual(groupNames(view.container), ["ranker", "widgets"]);
    await React.act(async () => setDevicePrefs({ sidebarGroupOrder: "created" }));
    assert.deepEqual(groupNames(view.container), ["widgets", "ranker"]);
    await groupAction(view.container, "ranker", "Move up");
    assert.deepEqual(groupNames(view.container), ["ranker", "widgets"]);
    assert.equal(readDevicePrefs().sidebarGroupOrder, "manual");
  } finally {
    await React.act(async () => setDevicePrefs({ sidebarGroupOrder: "manual" }));
    view.unmount();
    restore();
  }
});

void test("the chat rows name their project unless a folder heading names it", async () => {
  const restore = serveLocalApp([
    rawChat("a", "Tune", { repo_provider: "local", repo_path: "/tmp/ranker" }),
  ]);
  setDevicePrefs({ chatRowLayout: "project:beside" });
  for (const [groupBy, shown] of [["folder", false], ["status", true]] as const) {
    const view = await mount(true, { groupBy });
    await settle();
    assert.equal(view.container.querySelector("li")!.textContent!.includes("ranker"), shown, groupBy);
    view.unmount();
  }
  setDevicePrefs({ chatRowLayout: "" });
  restore();
});

/** Press a key on the page and return the event. */
async function pressKey(key: string, code: string, init: KeyboardEventInit = {}, type = "keydown") {
  const event = new window.KeyboardEvent(type, {
    key,
    code,
    bubbles: true,
    cancelable: true,
    ...init,
  });
  await React.act(async () => {
    document.body.dispatchEvent(event);
  });
  return event;
}

void test("the chat keys open chats from any place, and an open dialog holds them", async () => {
  const server = serveChats(200);
  const { container, unmount } = await mount(true);
  try {
    await settle();
    pushes.length = 0;
    await pressKey("}", "BracketRight", { metaKey: true, shiftKey: true });
    // A browser owns Cmd+1.
    assert.equal((await pressKey("1", "Digit1", { metaKey: true })).defaultPrevented, false);
    assert.deepEqual(pushes, ["/chat?chat=a"], container.innerHTML);
    // The composer asks for the same step after a send.
    await React.act(async () => void window.dispatchEvent(new window.Event("app:next-chat")));
    assert.deepEqual(pushes.splice(1), ["/chat?chat=a"]);
    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("data-state", "open");
    document.body.append(dialog);
    await pressKey("}", "BracketRight", { metaKey: true, shiftKey: true });
    dialog.remove();
    assert.equal(pushes.length, 1);
    await pressKey("n", "KeyN", { metaKey: true });
    assert.equal(pushes.length, 2);
    assert.match(pushes[1]!, /^\/chat\?new=/);
  } finally {
    unmount();
    server.restore();
  }
});

void test("the user's own keys switch between the recent chats, at once when they are without Ctrl", async () => {
  setKeyRules([
    { command: "thread.recent.next", key: "alt+q" },
    { command: "thread.recent.previous", key: "ctrl+j" },
  ]);
  const server = serveChats(200);
  const { unmount } = await mount(true);
  try {
    await settle();
    pushes.length = 0;
    await pressKey("Tab", "Tab", { ctrlKey: true });
    await pressKey("Control", "ControlLeft", {}, "keyup");
    assert.deepEqual(pushes, []);
    await pressKey("q", "KeyQ", { altKey: true });
    assert.equal(pushes.length, 1);
    await pressKey("j", "KeyJ", { ctrlKey: true });
    assert.equal(pushes.length, 1, "Ctrl is still down");
    await pressKey("Control", "ControlLeft", {}, "keyup");
    assert.equal(pushes.length, 2);
  } finally {
    setKeyRules(null);
    unmount();
    server.restore();
  }
});

void test("in the desktop app Ctrl+Tab picks a recent chat, Escape cancels, and the badge gets its count", async () => {
  const badges: number[] = [];
  Object.assign(window, {
    skynetDesktop: { setBadgeCount: async (count: number) => void badges.push(count) },
  });
  const server = serveChats(200);
  // The list is hidden, and its keys and badge still work.
  const { unmount } = await mount(false);
  try {
    await settle();
    assert.deepEqual(badges, [0]);
    pushes.length = 0;
    const ctrl = { ctrlKey: true };
    await pressKey("Tab", "Tab", ctrl);
    await pressKey("Escape", "Escape", ctrl);
    await pressKey("Control", "ControlLeft", {}, "keyup");
    assert.deepEqual(pushes, []);
    await pressKey("Tab", "Tab", ctrl);
    await pressKey("Tab", "Tab", ctrl);
    assert.match(
      document.querySelector('[role="listbox"] [aria-selected="true"]')?.textContent ?? "",
      /Tune the prompt/,
    );
    await pressKey("Control", "ControlLeft", {}, "keyup");
    assert.deepEqual(pushes, ["/chat?chat=a"]);
    await pressKey("1", "Digit1", { metaKey: true });
    assert.deepEqual(pushes, ["/chat?chat=a", "/chat?chat=a"]);
  } finally {
    unmount();
    server.restore();
    Reflect.deleteProperty(window, "skynetDesktop");
  }
});

void test("keys start a chat in the folder of the open chat, or with no project", async () => {
  setKeyRules([
    { command: "chat.newLocal", key: "alt+l" },
    { command: "chat.newWithoutProject", key: "alt+n" },
  ]);
  const restore = serveLocalApp([
    rawChat("a", "Tune", { repo_provider: "local", repo_path: "/tmp/ranker" }),
    rawChat("b", "Plain"),
  ]);
  const mocked = await import("./__fixtures__/next-navigation-mock");
  const at = (chat: string) => Object.assign(mocked.at, { path: "/chat", search: `chat=${chat}` });
  const newLocal = async (chat: string) => {
    at(chat);
    const view = await mount(true);
    try {
      await settle();
      return (await pressKey("l", "KeyL", { altKey: true })).defaultPrevented;
    } finally {
      view.unmount();
    }
  };
  pushes.length = 0;
  try {
    assert.equal(await newLocal("b"), false, "the chat has no folder");
    assert.equal(await newLocal("a"), true);
    assert.equal(pushes.length, 1);
    assert.match(decodeURIComponent(pushes[0]!), /\/tmp\/ranker/);
    const view = await mount(true);
    await settle();
    await pressKey("n", "KeyN", { altKey: true });
    view.unmount();
    assert.equal(pushes.length, 2);
    assert.doesNotMatch(pushes[1]!, /ranker/);
  } finally {
    Object.assign(mocked.at, { path: "/dashboard", search: "" });
    setKeyRules(null);
    restore();
  }
});
