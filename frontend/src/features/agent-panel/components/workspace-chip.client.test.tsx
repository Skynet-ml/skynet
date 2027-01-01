/*
 * Mounts the composer's workspace chip in jsdom: the desktop folder pick.
 * workspace-chip.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

import type { ChatWorkspace } from "../lib/chat-workspace";

// The repository picker's skeleton imports a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The chip's tooltip measures its trigger when focus returns to it; jsdom has no ResizeObserver.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The provider icons read a media query on import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { PAIRED_ENV, pairedFetch, READ_ONLY_ENV } = await import("@/shared/lib/__fixtures__/paired-fetch");
const { createRoot } = await import("react-dom/client");
const { WorkspaceChip } = await import("./WorkspaceChip");
const { MoveProjectMenu } = await import("./HeaderFolderActions");
const { CloudCostNotice } = await import("./CloudCostNotice");
const { PageFolderPicker } = await import("./PageFolderPicker");

after(() => dom.window.close());

const CLONE_SETTINGS = { folder: "/Users/me/projects", byOwner: false };
type Bridge = { pickFolder?: () => Promise<string | null> };
const win = dom.window as unknown as { __APP_ENV__?: unknown; skynetDesktop?: Bridge };

/** The chip with its workspace kept in state, as the composer keeps it. */
function Controlled({
  sent,
  allowFolder,
  start,
}: {
  sent: Array<ChatWorkspace | null>;
  allowFolder: boolean;
  start: ChatWorkspace | null;
}) {
  const [value, setValue] = React.useState(start);
  return (
    <WorkspaceChip
      value={value}
      onChange={(next) => {
        sent.push(next);
        setValue(next);
      }}
      allowFolder={allowFolder}
      chats={[]}
    />
  );
}

/**
 * Mount the chip and open its menu.
 *
 * Args:
 *   bridge: The desktop bridge; none is a plain browser.
 *   localMode: Whether the page is the local app; false is the web app.
 *   paired: Whether the page is open in a browser that used a pairing link.
 *   readOnly: Whether that link only reads.
 *   allowFolder: False for a chat on the web account.
 *   start: The workspace that the chat has at first.
 */
async function mount(
  bridge: Bridge | undefined,
  {
    localMode = true,
    paired = false,
    allowFolder = true,
    start = null,
    readOnly = false,
  }: { localMode?: boolean; paired?: boolean; readOnly?: boolean; allowFolder?: boolean; start?: ChatWorkspace | null } = {},
) {
  win.__APP_ENV__ = { ...(localMode && { localMode }), ...(paired && PAIRED_ENV), ...(readOnly && READ_ONLY_ENV) };
  win.skynetDesktop = bridge;
  const sent: Array<ChatWorkspace | null> = [];
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(
      <>
        <Controlled sent={sent} allowFolder={allowFolder} start={start} />
        {paired && <PageFolderPicker />}
      </>,
    ),
  );
  const chip = () => container.querySelector<HTMLButtonElement>('button[aria-label^="Project for this chat"]')!;
  await React.act(async () => chip().click());
  const item = (label: string) =>
    [...document.body.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent === label);
  return {
    sent,
    chip,
    bar: () => container.textContent!,
    item,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
      delete win.__APP_ENV__;
      delete win.skynetDesktop;
    },
  };
}

void test("a browser without the desktop bridge offers no folder", async () => {
  const view = await mount(undefined);
  try {
    assert.ok(view.item("Choose repository…"), "the menu did not open");
    assert.equal(view.item("Open folder…"), undefined);
  } finally {
    await view.unmount();
  }
});

void test("a paired browser looks for a folder in the page, and makes only calls that are open to it", async () => {
  const start: ChatWorkspace = { provider: "local", repository: null, path: "/Users/me/projects/ranker" };
  const before = globalThis.fetch;
  const bodies: unknown[] = [];
  const backend = pairedFetch((call, body) => {
    bodies.push(body);
    if (call.endsWith("/folders")) return { result: "/Users/me/new" };
    const [asked] = (body as { args: [string] }).args;
    return asked === ""
      ? { result: { path: "/Users/me", parent: "/Users", folders: [{ name: "new", path: "/Users/me/new" }] } }
      : { result: { path: asked, parent: "/Users/me", folders: [] } };
  });
  globalThis.fetch = backend.fetch;
  const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 20)));
  const view = await mount(undefined, { paired: true, start });
  try {
    assert.ok(view.item("ranker"));
    assert.equal(view.item("Choose repository…"), undefined);
    await React.act(async () => view.item("Open folder…")!.click());
    await settle();
    await React.act(async () => view.item("new")!.click());
    await settle();
    await React.act(async () => view.item("Use this folder")!.click());
    await settle();
    assert.deepEqual(bodies.at(-1), { path: "/Users/me/new" });
    assert.deepEqual(view.sent, [{ provider: "local", repository: null, path: "/Users/me/new" }]);
    assert.deepEqual(backend.refused, []);
  } finally {
    await view.unmount();
    globalThis.fetch = before;
  }
});

void test("a folder that opens after the user closed the dialog does not change the chat", async () => {
  const before = globalThis.fetch;
  let open = () => {};
  const backend = pairedFetch((call) =>
    call.endsWith("/folders")
      ? { result: "/Users/me" }
      : { result: { path: "/Users/me", parent: "/Users", folders: [] } },
  );
  globalThis.fetch = async (input, init) => {
    if (String(input).endsWith("/folders")) await new Promise<void>((done) => (open = done));
    return backend.fetch(input, init);
  };
  const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 20)));
  const view = await mount(undefined, { paired: true });
  try {
    await React.act(async () => view.item("Open folder…")!.click());
    await settle();
    await React.act(async () => view.item("Use this folder")!.click());
    await React.act(async () =>
      document.querySelector<HTMLButtonElement>('[data-slot=dialog-close]')!.click(),
    );
    await settle();
    assert.equal(document.querySelectorAll("[role=dialog]").length, 0);
    open();
    await settle();
    assert.ok(backend.sent.includes("POST /local/engine/folders"));
    assert.deepEqual(view.sent, []);
  } finally {
    await view.unmount();
    globalThis.fetch = before;
  }
});

void test("a link that only reads offers no folder, import, clone or copy", async () => {
  const start: ChatWorkspace = { provider: "local", repository: null, path: "/Users/me/projects/ranker" };
  const rows = ["Open folder…", "Import CLI sessions…", "Clone repository…", "Copy to another computer…"];
  const before = globalThis.fetch;
  globalThis.fetch = pairedFetch((call) =>
    call === "GET /local/engine/status" ? { state: "ready", accounts: [] } : { result: { targets: [], files: [] } },
  ).fetch;
  try {
    for (const readOnly of [false, true]) {
      const view = await mount(undefined, { paired: true, readOnly, start });
      await React.act(() => new Promise<void>((done) => setTimeout(done, 20)));
      const seen = rows.filter((row) => view.item(row));
      await view.unmount();
      assert.deepEqual(seen, readOnly ? [] : rows);
    }
  } finally {
    globalThis.fetch = before;
  }
});

void test("a paired browser can import, clone and copy, with calls that are open to it", async () => {
  const start: ChatWorkspace = { provider: "local", repository: null, path: "/Users/me/projects/ranker" };
  const before = globalThis.fetch;
  const backend = pairedFetch((call) =>
    call.startsWith("GET /local/cli-sessions")
      ? { sessions: [] }
      : call === "GET /local/engine/status"
        ? { state: "ready", accounts: [] }
        : { result: call.endsWith("/discover") ? { hosts: [] } : call.endsWith("/cloneSettings") ? CLONE_SETTINGS : { targets: [], files: [] } },
  );
  globalThis.fetch = backend.fetch;
  const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 20)));
  try {
    for (const [label, call] of [
      ["Import CLI sessions…", "GET /local/cli-sessions"],
      ["Clone repository…", "POST /local/engine/v1/projects/cloneSettings"],
      ["Copy to another computer…", "POST /local/engine/v1/projectCopies/prepare"],
    ] as const) {
      const view = await mount(undefined, { paired: true, start });
      await settle();
      const item = view.item(label);
      assert.ok(item, label);
      await React.act(async () => item.click());
      await settle();
      await view.unmount();
      assert.ok(backend.sent.includes(call), `${label}: ${backend.sent.join()}`);
    }
    assert.deepEqual(backend.refused, []);
  } finally {
    globalThis.fetch = before;
  }
});

void test("the web chat says that commands in a repository use wallet credit; the local app does not", async () => {
  const web = await mount(undefined, { localMode: false, allowFolder: false });
  try {
    assert.match(document.body.textContent ?? "", /cloud sandbox.*wallet credit.*your own keys/);
  } finally {
    await web.unmount();
  }
  const local = await mount(undefined);
  try {
    assert.doesNotMatch(document.body.textContent ?? "", /wallet credit/);
  } finally {
    await local.unmount();
  }
});

void test("the local app offers both a folder and a repository", async () => {
  const view = await mount({ pickFolder: async () => null });
  try {
    assert.ok(view.item("Open folder…"));
    assert.ok(view.item("Choose repository…"));
  } finally {
    await view.unmount();
  }
});

void test("a folder pick binds the chat to the local folder", async () => {
  const view = await mount({ pickFolder: async () => "/Users/me/projects/ranker" });
  try {
    await React.act(async () => view.item("Open folder…")!.click());
    assert.deepEqual(view.sent, [{ provider: "local", repository: null, path: "/Users/me/projects/ranker" }]);
    // Like the Claude app, the chip names the project.
    assert.equal(view.chip().textContent, "ranker");
  } finally {
    await view.unmount();
  }
});

void test("a cancelled folder dialog changes nothing", async () => {
  const view = await mount({ pickFolder: async () => null });
  try {
    await React.act(async () => view.item("Open folder…")!.click());
    assert.deepEqual(view.sent, []);
    assert.equal(view.chip().textContent, "This computer");
  } finally {
    await view.unmount();
  }
});

void test("the menu starts with This computer, checked while the chat has none", async () => {
  const view = await mount({ pickFolder: async () => "/Users/me/projects/ranker" });
  try {
    const first = document.body.querySelector<HTMLButtonElement>(".bui-menu button");
    assert.equal(first?.textContent, "This computer");
    assert.equal(first?.getAttribute("aria-current"), "true");
    await React.act(async () => view.item("Open folder…")!.click());
    await React.act(async () => view.chip().click());
    await React.act(async () => view.item("This computer")!.click());
    assert.deepEqual(view.sent.at(-1), null);
    assert.equal(view.chip().textContent, "This computer");
  } finally {
    await view.unmount();
  }
});

void test("on this computer, the menu says This computer once, and a folder chat still shows its place", async () => {
  const view = await mount({ pickFolder: async () => "/Users/me/projects/ranker" });
  const count = (text: string) => text.split("This computer").length - 1;
  try {
    const menu = document.body.querySelector(".bui-menu")!;
    assert.equal(count(menu.textContent!), 1);
    assert.ok(menu.textContent!.includes("Folders"));
    // The bar does not name the place twice.
    assert.equal(count(view.bar()), 1);
    // The name of the button replaces its text for a screen reader, so it holds the place too.
    assert.equal(view.chip().getAttribute("aria-label"), "Project for this chat: This computer");
    await React.act(async () => view.item("Open folder…")!.click());
    assert.equal(view.chip().getAttribute("aria-label"), "Project for this chat: ranker");
    assert.equal(view.bar(), "rankerThis computer");
  } finally {
    await view.unmount();
  }
});

for (const [name, options] of [
  ["a web chat in the local app", { allowFolder: false }],
  ["a chat in the web app", { localMode: false }],
] as const) {
  void test(`${name} says Cloud and never This computer`, async () => {
    const view = await mount(undefined, options);
    try {
      assert.equal(view.bar(), "Cloud");
      assert.equal(view.chip().getAttribute("aria-label"), "Project for this chat: Cloud");
      const first = document.body.querySelector<HTMLButtonElement>(".bui-menu button");
      assert.equal(first?.textContent, "Cloud");
      assert.equal(first?.getAttribute("aria-current"), "true");
      assert.ok(!document.body.textContent!.includes("This computer"));
    } finally {
      await view.unmount();
    }
  });
}

const REPO: ChatWorkspace = { provider: "github", repository: "acme/app", path: null, branch: null };

/** Mount the cost notice; `show` renders it again, as the panel does when the chat's repository changes. */
async function mountNotice() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  return {
    show: (chatId: string | null, workspace: ChatWorkspace | null) =>
      React.act(async () => root.render(<CloudCostNotice key={chatId} chatId={chatId} workspace={workspace} />)),
    text: () => container.textContent ?? "",
    dismiss: () => container.querySelector<HTMLButtonElement>('button[aria-label="Dismiss"]'),
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void test("the cost shows with no click when a chat gets a repository, until the user dismisses it", async () => {
  const cost = /cloud sandbox.*wallet credit.*your own keys/;
  const view = await mountNotice();
  try {
    await view.show("chat-1", null);
    assert.equal(view.text(), "");
    // The agent's set_environment changes only the shown workspace.
    await view.show("chat-1", REPO);
    assert.match(view.text(), cost);
    await React.act(async () => view.dismiss()!.click());
    assert.equal(view.text(), "");
    await view.show("chat-2", REPO);
    assert.match(view.text(), cost);
    await view.show("chat-1", { ...REPO, repository: "acme/other" });
    assert.equal(view.text(), "", "the notice came back in a chat that dismissed it");
  } finally {
    await view.unmount();
    dom.window.localStorage.clear();
  }
});

void test("a new chat keeps the cost notice, and other places have none", async () => {
  const view = await mountNotice();
  try {
    await view.show(null, REPO);
    assert.match(view.text(), /wallet credit/);
    assert.equal(view.dismiss(), null);
    await view.show("chat-3", { provider: "gitlab", repository: "acme/app", path: null });
    assert.equal(view.text(), "");
    await view.show("chat-3", { provider: "local", repository: null, path: "/tmp/app" });
    assert.equal(view.text(), "");
  } finally {
    await view.unmount();
  }
});

void test("the branch list says that it loads, and that it failed", async () => {
  const real = globalThis.fetch;
  let answer: (response: Response) => void = () => undefined;
  globalThis.fetch = (() => new Promise((done) => (answer = done))) as typeof fetch;
  const view = await mount(undefined, {
    localMode: false,
    allowFolder: false,
    start: { ...REPO, branch: "dev" },
  });
  const menu = () => document.querySelector("[data-radix-popper-content-wrapper]")?.textContent;
  try {
    await React.act(async () =>
      document.querySelector<HTMLButtonElement>('button[aria-label$=": dev"]')!.click(),
    );
    assert.match(menu() ?? "", /Loading branches/);
    await React.act(async () => {
      answer(Response.json({ detail: "no" }, { status: 404 }));
      await new Promise<void>((done) => setTimeout(done, 60));
    });
    assert.match(menu() ?? "", /did not load/);
    assert.doesNotMatch(menu() ?? "", /No match/i);
  } finally {
    await view.unmount();
    globalThis.fetch = real;
  }
});

void test("the user adds a repository to a web chat, and removes it again", async () => {
  const repo = (full_name: string) => ({ full_name, default_branch: "main", private: false, description: null });
  const real = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    return Response.json(
      url.includes("branches")
        ? { branches: ["main", "dev"], default_branch: "main" }
        : url.includes("repos")
          ? { repositories: [repo("acme/app"), repo("acme/site")] }
          : { connected: true, can_read_repos: true, username: "ann" },
    );
  }) as typeof fetch;
  const view = await mount(undefined, { localMode: false, allowFolder: false, start: REPO });
  const settle = () => React.act(async () => new Promise<void>((done) => setTimeout(done, 60)));
  const last = () => view.sent.at(-1);
  try {
    await React.act(async () => view.item("Add another repository…")!.click());
    await settle();
    const row = [...document.querySelectorAll<HTMLElement>("[role=dialog] button, [role=dialog] [role=option]")].find(
      (el) => el.textContent?.includes("acme/site"),
    );
    assert.ok(row, document.querySelector("[role=dialog]")?.textContent ?? "no dialog");
    await React.act(async () => row.click());
    await settle();
    assert.deepEqual(last(), { ...REPO, extras: [{ repository: "acme/site", branch: null }] });

    const chip = () => document.querySelector<HTMLButtonElement>('button[aria-label^="acme/site"]')!;
    await React.act(async () => chip().click());
    await React.act(async () => view.item("dev")!.click());
    assert.deepEqual(last()?.extras, [{ repository: "acme/site", branch: "dev" }]);
    await React.act(async () => chip().click());
    await React.act(async () => view.item("Remove from this chat")!.click());
    assert.deepEqual(last(), REPO);
  } finally {
    await view.unmount();
    globalThis.fetch = real;
  }
});

void test("a paired browser moves a chat to a folder that it finds in the page", async () => {
  win.__APP_ENV__ = PAIRED_ENV;
  const before = globalThis.fetch;
  const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 30)));
  const moves: unknown[] = [];
  const backend = pairedFetch((call, body) => {
    if (call.includes("/threads/moveTo")) moves.push([call.split("/").at(-1), ...(body as { args: unknown[] }).args]);
    if (call.endsWith("/folders")) return { result: "/Users/me/real" };
    if (call.endsWith("/browse")) return { result: { path: "/Users/me", parent: "/Users", folders: [] } };
    return { result: null };
  });
  globalThis.fetch = backend.fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const current = { provider: "local" as const, repository: null, path: "/Users/me/app" };
  React.act(() =>
    root.render(
      <>
        <MoveProjectMenu chatId="c1" current={current} chats={[]} busy={false} onMoved={() => {}} />
        <PageFolderPicker />
      </>,
    ),
  );
  const control = (text: string) =>
    [...document.querySelectorAll<HTMLElement>("[role=menuitem], button")].find((el) => el.textContent === text)!;
  try {
    for (const label of ["Open folder…", "Work in another folder…"]) {
      React.act(() => {
        host
          .querySelector("button")!
          .dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
      await settle();
      await React.act(async () => control(label).click());
      await settle();
      await React.act(async () => control("Use this folder").click());
      await settle();
    }
    assert.deepEqual(moves, [
      ["moveToProject", "c1", "/Users/me/real"],
      ["moveToFolder", "c1", "/Users/me/real"],
    ]);
    assert.deepEqual(backend.refused, []);
  } finally {
    await React.act(async () => root.unmount());
    host.remove();
    delete win.__APP_ENV__;
    globalThis.fetch = before;
  }
});

/** Opens the page's folder question from `view`, does `change`, and tells if the question is still open and what was picked. */
async function lateFolder(
  view: (picked: unknown[], changed: boolean) => React.ReactNode,
  opener: (host: HTMLElement) => void,
  change: "unmount" | "update",
) {
  win.__APP_ENV__ = PAIRED_ENV;
  const before = globalThis.fetch;
  const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 30)));
  const picked: unknown[] = [];
  const backend = pairedFetch((call) => {
    if (call.includes("/threads/moveTo")) picked.push(call.split("/").at(-1));
    if (call.endsWith("/folders")) return { result: "/Users/me/real" };
    if (call.endsWith("/browse")) return { result: { path: "/Users/me", parent: "/Users", folders: [] } };
    return { result: null };
  });
  globalThis.fetch = backend.fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const show = (node: React.ReactNode) =>
    React.act(async () => root.render(<><div>{node}</div><PageFolderPicker /></>));
  const control = (text: string) =>
    [...document.querySelectorAll<HTMLElement>("[role=menuitem], button")].find((el) => el.textContent === text);
  try {
    await show(view(picked, false));
    await React.act(async () => opener(host));
    await settle();
    await React.act(async () => control("Open folder…")!.click());
    await settle();
    assert.ok(control("Use this folder"), "the page did not ask for a folder");
    await show(change === "unmount" ? null : view(picked, true));
    await settle();
    const open = control("Use this folder") !== undefined;
    await React.act(async () => control("Use this folder")?.click());
    await settle();
    return { open, picked };
  } finally {
    await React.act(async () => root.unmount());
    host.remove();
    delete win.__APP_ENV__;
    globalThis.fetch = before;
  }
}

const pressChip = (host: HTMLElement) =>
  host.querySelector<HTMLButtonElement>('button[aria-label^="Project for this chat"]')!.click();
const pressMenu = (host: HTMLElement) =>
  void host.querySelector("button")!.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
const inFolder = (path: string): ChatWorkspace => ({ provider: "local", repository: null, path });

for (const change of ["unmount", "update"] as const) {
  const when = change === "unmount" ? "the chat leaves the page" : "the folder changes";
  void test(`the chip's folder question ends when ${when}`, async () => {
    const result = await lateFolder(
      (picked, changed) => (
        <WorkspaceChip
          chatId="c1"
          value={inFolder(changed ? "/b" : "/a")}
          onChange={(next) => picked.push(next)}
          allowFolder
          chats={[]}
        />
      ),
      pressChip,
      change,
    );
    assert.deepEqual(result, { open: false, picked: [] });
  });
  void test(`the move's folder question ends when ${when}`, async () => {
    const result = await lateFolder(
      (_, changed) => (
        <MoveProjectMenu chatId="c1" current={inFolder(changed ? "/b" : "/a")} chats={[]} busy={false} onMoved={() => {}} />
      ),
      pressMenu,
      change,
    );
    assert.deepEqual(result, { open: false, picked: [] });
  });
}

void test("the chip's folder question ends when another new chat is open", async () => {
  const result = await lateFolder(
    (picked, changed) => (
      <WorkspaceChip
        chatId={changed ? "draft-2" : "draft-1"}
        value={null}
        onChange={(next) => picked.push(next)}
        allowFolder
        chats={[]}
      />
    ),
    pressChip,
    "update",
  );
  assert.deepEqual(result, { open: false, picked: [] });
});

for (const order of ["first", "last"] as const)
  void test(`the newest pick of a Linux folder wins when it opens ${order}`, async () => {
    const folder = (name: string) => `\\\\wsl.localhost\\Ubuntu\\home\\${name}`;
    const open: Record<string, () => void> = {};
    const fetchBefore = globalThis.fetch;
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/engine/status")) return Response.json({ state: "ready", accounts: [] });
      if (!url.includes("openWslFolder")) return Response.json({ result: null });
      const path = (JSON.parse(String(init?.body)) as { args: [{ folder: string }] }).args[0].folder;
      await new Promise<void>((done) => (open[path] = done));
      return Response.json({ result: { environmentId: "linux", folder: path } });
    }) as typeof fetch;
    const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 50)));
    const picks = [folder("a"), folder("b")];
    const view = await mount({ pickFolder: async () => picks.shift()! });
    try {
      await settle();
      await React.act(async () => view.item("Open folder…")!.click());
      await settle();
      await React.act(async () => view.chip().click());
      await React.act(async () => view.item("Open folder…")!.click());
      await settle();
      for (const name of order === "first" ? ["b", "a"] : ["a", "b"]) {
        open[folder(name)]!();
        await settle();
      }
      assert.deepEqual(view.sent.map((workspace) => workspace?.path), [folder("b")]);
    } finally {
      await view.unmount();
      globalThis.fetch = fetchBefore;
    }
  });

void test("the app's folder window gives no folder to a chat that changed while it was open", async () => {
  let pick = (_: string) => {};
  const sent: unknown[] = [];
  const chip = (value: ChatWorkspace) => (
    <WorkspaceChip chatId="c1" value={value} onChange={(next) => sent.push(next)} allowFolder chats={[]} />
  );
  win.__APP_ENV__ = { localMode: true };
  win.skynetDesktop = { pickFolder: () => new Promise<string>((done) => (pick = done)) } as unknown as Bridge;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  try {
    await React.act(async () => root.render(chip(inFolder("/a"))));
    await React.act(async () => pressChip(host));
    await React.act(async () =>
      [...document.querySelectorAll("button")].find((el) => el.textContent === "Open folder…")!.click(),
    );
    await React.act(async () => root.render(chip(inFolder("/b"))));
    await React.act(async () => pick("/late"));
    assert.deepEqual(sent, []);
  } finally {
    await React.act(async () => root.unmount());
    host.remove();
    delete win.__APP_ENV__;
    delete win.skynetDesktop;
  }
});
