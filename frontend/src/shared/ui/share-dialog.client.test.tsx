/*
 * Mounts the share dialogs in jsdom as the Mac app does, with a linked hosted account.
 * share-dialog.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, mock, test } from "node:test";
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

let calls: string[] = [];
let bodies: string[] = [];
let answerSearch: ((prefix: string) => Promise<string[]>) | null = null;
let statusFails = false;
let sharingFails = false;
let sharingHangs = false;
let removalFails = false;
/** The members of every object; the default is one friend per object. */
let people: string[] | null = null;
globalThis.fetch = ((input: string, init?: RequestInit) => {
  const path = input.replace("http://localhost:8000", "");
  calls.push(`${init?.method ?? "GET"} ${path}`);
  if (typeof init?.body === "string") bodies.push(init.body);
  const json = (body: unknown, status = 200) =>
    Promise.resolve(new Response(JSON.stringify(body), { status }));
  if (path === "/local/hosted-link/status")
    return statusFails
      ? json({ detail: "down" }, 500)
      : json({ linked: true, account_email: "me@x.test" });
  if (path === "/local/hosted-link/whoami") return json({ email: "me@x.test", name: "Me" });
  if (path.includes("/users/search")) {
    const prefix = new URL(input, "http://localhost").searchParams.get("q") ?? "";
    if (answerSearch) return answerSearch(prefix).then((usernames) => json({ usernames }));
    return json({ usernames: ["noa@x.test", "nir@x.test"] });
  }
  const id = /\/(?:conversations|optimizations)\/([^/]+)\/(?:sharing|visibility)/.exec(path)?.[1];
  if (!id) return json({});
  if (sharingFails) return json({ detail: "down" }, 502);
  if (sharingHangs) return new Promise<Response>(() => {});
  if (people && init?.method === "DELETE") {
    if (removalFails) return json({ detail: "down" }, 500);
    const name = decodeURIComponent(path.split("/").at(-1)!);
    people = people.filter((each) => each !== name);
  }
  if (people && init?.method === "POST") {
    const { username } = JSON.parse(String(init.body)) as { username: string };
    people = [...people.filter((each) => each !== username), username];
  }
  return json({
    is_private: true,
    general_access: "anyone",
    general_role: "viewer",
    token: `tok-${id}`,
    owner: "me@x.test",
    members: (people ?? [`friend-of-${id}`]).map((username) => ({ username, role: "viewer" })),
  });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { ObjectShareDialog } = await import("./share-dialog");
const { ChatShareDialog } = await import("@/features/agent-panel/components/ChatShareDialog");
const { ShareDialog } = await import("@/features/optimizations/components/ShareDialog");
const { ToastContainer, toast } = await import("react-toastify");
const { cancelHeldDeletes } = await import("@/shared/ui/undo-delete");
const api = await import("@/shared/lib/api");

after(() => dom.window.close());

const noop = () => {};
const linkReads = () => calls.filter((call) => call.includes("/local/hosted-link/")).length;
const dialogText = () => document.querySelector('[role="dialog"]')?.textContent ?? "";

/** Mount nodes in one root, so a second `show` updates the same dialog. */
function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  return {
    show: (node: React.ReactNode) =>
      React.act(async () => {
        root.render(
          <SessionProvider
            session={{ user: { email: "local@example.test" }, expires: "2099-01-01" }}
            refetchOnWindowFocus={false}
          >
            <TooltipProvider>{node}</TooltipProvider>
          </SessionProvider>,
        );
        await new Promise((resolve) => setTimeout(resolve, 50));
      }),
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void test("closed share dialogs do not read the hosted link", async () => {
  const { show, unmount } = mount();
  calls = [];
  await show(
    ["r1", "r2", "r3"].map((id) => (
      <ShareDialog key={id} optimizationId={id} open={false} onOpenChange={noop} hideTrigger />
    )),
  );
  assert.deepEqual(calls, []);
  await unmount();
});

void test("opening the dialog reads the link again after a failed read", async () => {
  const { show, unmount } = mount();
  const chat = (open: boolean) => (
    <ChatShareDialog conversationId="hosted:c1" open={open} onOpenChange={noop} />
  );
  statusFails = true;
  await show(chat(true));
  assert.doesNotMatch(dialogText(), /\(you\)/i);
  await show(chat(false));
  statusFails = false;
  calls = [];
  await show(chat(true));
  assert.ok(linkReads() > 0, calls.join("\n"));
  assert.match(dialogText(), /\(you\)/i);
  await unmount();
});

void test("the dialog shows the sharing state of the item it opens on", async () => {
  const chat = (id: string, open: boolean) => (
    <ChatShareDialog conversationId={id} open={open} onOpenChange={noop} />
  );
  const run = (id: string, open: boolean) => (
    <ShareDialog optimizationId={id} source="hosted" open={open} onOpenChange={noop} hideTrigger />
  );
  for (const [item, first, second] of [
    [chat, "hosted:a", "hosted:b"],
    [run, "a", "b"],
  ] as const) {
    const { show, unmount } = mount();
    await show(item(first, true));
    assert.match(dialogText(), /friend-of-a/);
    await show(item(first, false));
    await show(item(second, false));
    await show(item(second, true));
    assert.match(dialogText(), /friend-of-b/);
    assert.doesNotMatch(dialogText(), /friend-of-a|tok-a/);
    await unmount();
  }
});

void test("a hosted run shares through the hosted proxy with a hosted link", async () => {
  const { show, unmount } = mount();
  calls = [];
  await show(
    <ShareDialog optimizationId="r9" source="hosted" open onOpenChange={noop} hideTrigger />,
  );
  assert.ok(calls.includes("GET /local/hosted/optimizations/r9/sharing"), calls.join("\n"));
  assert.match(dialogText(), /https:\/\/app\.test\/share\/tok-r9/);
  await unmount();
});

void test("an open dialog sets the point around which the page steps back", async () => {
  const page = document.createElement("main");
  page.className = "page-step-back";
  Object.defineProperty(page, "offsetHeight", { value: 2000 });
  page.getBoundingClientRect = () => ({ top: -100, height: 2000 }) as DOMRect;
  document.body.append(page);
  const { show, unmount } = mount();
  const run = (open: boolean) => (
    <ShareDialog optimizationId="r1" open={open} onOpenChange={noop} hideTrigger />
  );
  await show(run(false));
  assert.equal(page.style.transformOrigin, "");
  await show(run(true));
  assert.equal(page.style.transformOrigin, `50% ${window.innerHeight / 2 + 100}px`);
  await unmount();
  page.remove();
});

void test("the loading dialog draws the rows that the loaded dialog had", async () => {
  const rows = () => document.querySelectorAll('[role="dialog"] .space-y-3 > *').length;
  const run = (id: string) => (
    <ShareDialog optimizationId={id} source="hosted" open onOpenChange={noop} hideTrigger />
  );
  const loaded = mount();
  await loaded.show(run("r1"));
  assert.match(dialogText(), /tok-r1/);
  const loadedRows = rows();
  await loaded.unmount();
  sharingHangs = true;
  const loading = mount();
  await loading.show(run("r2"));
  assert.doesNotMatch(dialogText(), /tok-r2/);
  assert.equal(rows(), loadedRows);
  sharingHangs = false;
  await loading.unmount();
});

void test("a run on this Mac keeps only its Explore row", async () => {
  const { show, unmount } = mount();
  calls = [];
  await show(<ShareDialog optimizationId="r9" open onOpenChange={noop} hideTrigger />);
  assert.ok(calls.includes("GET /optimizations/r9/sharing"), calls.join("\n"));
  assert.doesNotMatch(dialogText(), /friend-of-r9|tok-r9/);
  assert.ok(document.querySelector('[role="dialog"] [role="combobox"]'));
  await unmount();
});

void test("each run sharing call goes to the source of the run", async () => {
  const member = { username: "pal@x.test", role: "viewer" } as const;
  for (const [source, prefix] of [
    ["hosted", "/local/hosted"],
    ["local", ""],
  ] as const) {
    calls = [];
    await api.getSharing("r9", source);
    await api.putSharing("r9", { general_access: "anyone" }, source);
    await api.setOptimizationVisibility("r9", true, source);
    await api.addShareMember("r9", member, source);
    await api.updateShareMember("r9", member.username, { role: "editor" }, source);
    await api.removeShareMember("r9", member.username, source);
    await api.transferOwnership("r9", member.username, source);
    const run = `${prefix}/optimizations/r9`;
    assert.deepEqual(calls, [
      `GET ${run}/sharing`,
      `PUT ${run}/sharing`,
      `PUT ${run}/visibility`,
      `POST ${run}/sharing/members`,
      `PATCH ${run}/sharing/members/pal%40x.test`,
      `DELETE ${run}/sharing/members/pal%40x.test`,
      `POST ${run}/sharing/transfer`,
    ]);
  }
});

void test("arrow keys pick an invite result, and Enter alone keeps the typed name", async () => {
  const { show, unmount } = mount();
  // A run with an owner on the hosted account has the invite field.
  await show(<ShareDialog optimizationId="r9" source="hosted" open onOpenChange={noop} hideTrigger />);
  const input = document.querySelector<HTMLInputElement>('[role="dialog"] input[role="combobox"]')!;
  const type = (text: string) =>
    React.act(async () => {
      input.focus();
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
        input,
        text,
      );
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      await new Promise((resolve) => setTimeout(resolve, 300));
    });
  const press = (key: string) =>
    React.act(async () => {
      input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true }));
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
  const active = () =>
    document.getElementById(input.getAttribute("aria-activedescendant") ?? "")?.textContent;
  const invited = () => calls.filter((call) => call.startsWith("POST") && call.includes("members"));

  calls = [];
  // jsdom has no layout, so it has no scrollIntoView.
  dom.window.Element.prototype.scrollIntoView = () => {};
  await type("n");
  assert.equal(document.querySelectorAll('[role="listbox"] > [role="option"]').length, 2);
  assert.equal(input.getAttribute("aria-expanded"), "true");
  assert.equal(active(), undefined);
  await press("ArrowDown");
  assert.equal(active(), "noa@x.test");
  await press("ArrowDown");
  assert.equal(active(), "nir@x.test");
  await type("ni");
  assert.equal(active(), undefined);

  bodies = [];
  await press("Enter");
  assert.equal(JSON.parse(bodies.at(-1)!).username, "ni");
  await type("n");
  await press("ArrowUp");
  await press("Enter");
  assert.equal(JSON.parse(bodies.at(-1)!).username, "nir@x.test");
  assert.equal(invited().length, 2);
  await unmount();
});

void test("a list for older text cannot be marked, also when its answer is late", async () => {
  const { show, unmount } = mount();
  const answers = new Map<string, (names: string[]) => void>();
  answerSearch = (prefix) => new Promise((resolve) => answers.set(prefix, resolve));
  await show(<ShareDialog optimizationId="r9" source="hosted" open onOpenChange={noop} hideTrigger />);
  const input = document.querySelector<HTMLInputElement>('[role="dialog"] input[role="combobox"]')!;
  const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
  const type = (text: string, ms: number) =>
    React.act(async () => {
      input.focus();
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
        input,
        text,
      );
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      await wait(ms);
    });
  const press = (key: string) =>
    React.act(async () => {
      input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true }));
      await wait(20);
    });
  const answer = (prefix: string, names: string[]) =>
    React.act(async () => {
      answers.get(prefix)!(names);
      await wait(20);
    });
  const options = () =>
    [...document.querySelectorAll('[role="listbox"] > [role="option"]')].map((o) => o.textContent);
  const active = () => input.getAttribute("aria-activedescendant");
  dom.window.Element.prototype.scrollIntoView = () => {};

  await type("m", 250);
  await answer("m", ["mike", "maya"]);
  assert.deepEqual(options(), ["mike", "maya"]);
  // The search for "ma" has not started yet; the list for "m" is gone at once.
  await type("ma", 0);
  await press("ArrowDown");
  assert.deepEqual(options(), []);
  assert.equal(active(), null);

  await React.act(() => wait(250));
  await type("may", 250);
  await answer("may", ["maya"]);
  await answer("ma", ["mark", "maya"]);
  assert.deepEqual(options(), ["maya"]);

  // An answer that comes in the pause before the next search is late too.
  await type("n", 250);
  await type("ni", 0);
  await answer("n", ["noa"]);
  assert.deepEqual(options(), []);

  await type("", 250);
  assert.equal(input.getAttribute("aria-expanded"), "false");
  bodies = [];
  await type("ma", 250);
  await press("ArrowDown");
  await press("Enter");
  assert.equal(JSON.parse(bodies.at(-1)!).username, "ma");
  answerSearch = null;
  await unmount();
});

void test("only a chat gets the Web mode advice", async () => {
  const unused = () => Promise.reject(new Error("a local item makes no sharing call"));
  for (const kind of ["chat", "artifact"] as const) {
    const { show, unmount } = mount();
    await show(
      <ObjectShareDialog
        target={{
          kind,
          load: unused,
          put: unused,
          addMember: unused,
          updateMember: unused,
          removeMember: unused,
          transfer: unused,
          linkPath: (token) => `/${token}`,
        }}
        open
        onOpenChange={noop}
        hideTrigger
      />,
    );
    assert.match(dialogText(), /Local items cannot be shared/);
    assert.equal(/Web mode/.test(dialogText()), kind === "chat", dialogText());
    await unmount();
  }
});

void test("a failed load of a hosted item offers a retry", async () => {
  for (const item of [
    <ChatShareDialog key="chat" conversationId="hosted:c1" open onOpenChange={noop} />,
    <ShareDialog
      key="run"
      optimizationId="r1"
      source="hosted"
      open
      onOpenChange={noop}
      hideTrigger
    />,
  ]) {
    const { show, unmount } = mount();
    sharingFails = true;
    await show(item);
    assert.doesNotMatch(dialogText(), /Loading/);
    const retry = [...document.querySelectorAll('[role="dialog"] button')].find(
      (button) => button.textContent === "Try again",
    );
    assert.ok(retry);
    sharingFails = false;
    await React.act(async () => {
      (retry as HTMLElement).click();
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    assert.match(dialogText(), /friend-of-/);
    await unmount();
  }
});

void test("each copy of the share link is announced", async () => {
  Object.defineProperty(dom.window.navigator, "clipboard", {
    configurable: true,
    value: { writeText: async () => undefined },
  });
  if (navigator !== dom.window.navigator)
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: dom.window.navigator.clipboard,
    });
  const { show, unmount } = mount();
  await show(
    <ShareDialog optimizationId="r1" source="hosted" open onOpenChange={noop} hideTrigger />,
  );
  const button = document.querySelector<HTMLElement>('[role="dialog"] [aria-label="Copy link"]');
  const region = button?.parentElement?.querySelector('[role="status"]');
  assert.ok(button && region, dialogText());
  assert.equal(region.textContent, "", "the empty region is there before the copy");
  const copy = () =>
    React.act(async () => {
      button.click();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
  await copy();
  assert.equal(region.textContent, "Link copied");
  assert.equal(button.getAttribute("aria-label"), "Copy link", "the name is not read as well");
  const first = region.firstChild;
  await copy();
  assert.equal(region.textContent, "Link copied");
  assert.notEqual(region.firstChild, first, "a second copy adds a new node");
  await unmount();
});

let start = Date.now();
const settle = () =>
  React.act(async () => {
    for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setTimeout(resolve, 5));
  });
/** Open the dialog of a run with three members, next to the messages, and remove the second. */
async function mountRemoved() {
  people = ["ana@x.test", "ben@x.test", "cat@x.test"];
  removalFails = false;
  toast.dismiss();
  mock.timers.enable({ apis: ["setInterval", "Date"], now: (start += 3_600_000) });
  const view = mount();
  await view.show(
    <>
      <ToastContainer />
      <ShareDialog optimizationId="r7" source="hosted" open onOpenChange={noop} hideTrigger />
    </>,
  );
  calls = [];
  const names = () =>
    [...document.querySelectorAll('[role="dialog"] span[title]')]
      .filter((el) => !el.closest("[data-leaving]"))
      .map((el) => el.getAttribute("title"));
  assert.deepEqual(names(), ["me@x.test", "ana@x.test", "ben@x.test", "cat@x.test"]);
  await React.act(async () => {
    [...document.querySelectorAll('[role="dialog"] [aria-label="Remove access"]')][1]!.dispatchEvent(
      new dom.window.MouseEvent("click", { bubbles: true, detail: 1 }),
    );
  });
  await settle();
  const message = () => document.querySelector<HTMLElement>('.Toastify__toast[data-in="true"]');
  return {
    names,
    message,
    sent: () => calls.filter((call) => /^(DELETE|POST)/.test(call)),
    timeEnds: async () => {
      await React.act(async () => {
        for (let i = 0; i < 40; i += 1) mock.timers.tick(200);
      });
      await settle();
    },
    invite: async (name: string) => {
      const input = document.querySelector<HTMLInputElement>(
        '[role="dialog"] input[role="combobox"]',
      )!;
      await React.act(async () => {
        Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
          input,
          name,
        );
        input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
      await React.act(async () => {
        input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
      await settle();
    },
    end: async () => {
      await React.act(async () => {
        cancelHeldDeletes();
        toast.dismiss();
      });
      await view.unmount();
      mock.timers.reset();
      people = null;
    },
  };
}
const DELETE_BEN = "DELETE /local/hosted/optimizations/r7/sharing/members/ben%40x.test";

void test("a removed member leaves at once, keeps access until the message closes, and Undo takes it back", async () => {
  const view = await mountRemoved();
  try {
    assert.deepEqual(view.names(), ["me@x.test", "ana@x.test", "cat@x.test"]);
    assert.match(dialogText(), /access3/, "the count is without the member");
    assert.match(view.message()!.textContent!, /ben@x\.test.*keep access until this message closes/);
    assert.deepEqual(view.sent(), []);
    await React.act(async () => view.message()!.querySelector("button")!.click());
    assert.deepEqual(view.names(), ["me@x.test", "ana@x.test", "ben@x.test", "cat@x.test"]);
    await view.timeEnds();
    assert.deepEqual(view.sent(), []);
  } finally {
    await view.end();
  }
});

void test("the removal goes out when the message closes, and a new invite shows the person again", async () => {
  const view = await mountRemoved();
  try {
    await view.timeEnds();
    assert.deepEqual(view.sent(), [DELETE_BEN]);
    assert.deepEqual(view.names(), ["me@x.test", "ana@x.test", "cat@x.test"]);
    await view.invite("ben@x.test");
    assert.deepEqual(view.names(), ["me@x.test", "ana@x.test", "cat@x.test", "ben@x.test"]);
  } finally {
    await view.end();
  }
});

void test("a refused removal shows the member again and says that the access stays", async () => {
  const view = await mountRemoved();
  try {
    removalFails = true;
    await view.timeEnds();
    assert.deepEqual(view.names(), ["me@x.test", "ana@x.test", "ben@x.test", "cat@x.test"]);
    assert.match(view.message()!.textContent!, /ben@x\.test.* still has access/);
  } finally {
    await view.end();
  }
});

void test("an invite in the Undo time takes the removal back", async () => {
  const view = await mountRemoved();
  try {
    await view.invite("ben@x.test");
    assert.equal(view.names().filter((name) => name === "ben@x.test").length, 1);
    await view.timeEnds();
    assert.deepEqual(view.sent(), ["POST /local/hosted/optimizations/r7/sharing/members"]);
  } finally {
    await view.end();
  }
});

void test("the first Escape closes only the open invite list", async () => {
  const { show, unmount } = mount();
  let closed = 0;
  await show(
    <ShareDialog
      optimizationId="r9"
      source="hosted"
      open
      onOpenChange={() => (closed += 1)}
      hideTrigger
    />,
  );
  const input = document.querySelector<HTMLInputElement>('[role="dialog"] input[role="combobox"]')!;
  await React.act(async () => {
    input.focus();
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
      input,
      "n",
    );
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    await new Promise((resolve) => setTimeout(resolve, 300));
  });
  const escape = () =>
    React.act(async () => {
      input.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
      );
    });
  assert.ok(document.querySelector('[role="listbox"]'));
  await escape();
  assert.equal(document.querySelector('[role="listbox"]'), null);
  assert.equal(closed, 0);
  assert.equal(input.value, "n");
  await escape();
  assert.equal(closed, 1);
  await unmount();
});
