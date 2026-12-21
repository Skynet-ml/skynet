/*
 * Mounts the sidebar Chats view in jsdom: its heading, and the Fork item of
 * a chat row's menu (the copy opens), and rows that show no repository name.
 * Also mounts the optimizations heading's New chat button and the collapsed
 * rail's one.
 * sidebar-chats.render.test.ts runs this file through jiti inside
 * `npm run test:unit`, with next/navigation swapped for
 * __fixtures__/next-navigation-mock.ts.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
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
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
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
const { SidebarChats } = await import("./SidebarMode");
const { NewChatButton, RailNewChatButton } = await import("./SidebarHeadingActions");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { toast } = await import("react-toastify");
// The same file that next/navigation resolves to in this run, so it holds the same pushes.
const { pushes } = await import("./__fixtures__/next-navigation-mock");

after(() => dom.window.close());

/** Mount the Chats view, inactive so it loads no list unless `active` is set. */
async function mount(active = false) {
  window.localStorage.clear();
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

void test("the Chats heading shows its own New chat and not the tour's one", async () => {
  const view = await mount();
  try {
    assert.ok(
      view.container.querySelector('button[aria-label="New chat"]'),
      view.container.innerHTML,
    );
    assert.equal(view.container.querySelector('[data-setup="new-chat"]'), null);
  } finally {
    view.unmount();
  }
});

void test("the optimizations New chat is New optimization and opens /submit while the agent is off", async (t) => {
  t.after(() => delete process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  /** Render the button under the flag value, click it, and return its label. */
  const renderAndClick = async (flag: string) => {
    process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = flag;
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en" key={flag}>
          <TooltipProvider>
            <NewChatButton />
          </TooltipProvider>
        </LocaleProvider>,
      ),
    );
    const button = container.querySelector<HTMLButtonElement>('[data-setup="new-chat"]');
    assert.ok(button, container.innerHTML);
    await React.act(async () => button.click());
    return button.getAttribute("aria-label");
  };
  try {
    pushes.length = 0;
    assert.equal(await renderAndClick("0"), "New optimization");
    assert.equal(await renderAndClick("1"), "New chat");
    assert.deepEqual(pushes, ["/submit", "/chat?new=1"]);
  } finally {
    React.act(() => root.unmount());
    container.remove();
  }
});

void test("the collapsed rail offers New optimization while the agent is off", async (t) => {
  t.after(() => delete process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT);
  process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "0";
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  /** Render the rail entry, collapsed or not. */
  const render = (collapsed: boolean) =>
    React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <RailNewChatButton collapsed={collapsed} />
          </TooltipProvider>
        </LocaleProvider>,
      ),
    );
  try {
    pushes.length = 0;
    await render(true);
    const button = container.querySelector<HTMLButtonElement>(
      'button[aria-label="New optimization"]',
    );
    assert.ok(button, container.innerHTML);
    await React.act(async () => button.click());
    assert.deepEqual(pushes, ["/submit"]);
    // Expanded, the optimizations heading holds the button instead.
    await render(false);
    assert.equal(container.querySelector("button"), null);
  } finally {
    React.act(() => root.unmount());
    container.remove();
  }
});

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
