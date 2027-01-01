/*
 * Mounts the dialog that makes chats from CLI sessions in jsdom.
 * session-import.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The list's skeleton imports a stylesheet, which Node cannot load.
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
  // The tooltips measure their trigger; jsdom has no ResizeObserver.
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

const { createRoot } = await import("react-dom/client");
const { SessionImportDialog } = await import("./SessionImportDialog");
const { msg } = await import("@/shared/lib/messages");

after(() => dom.window.close());

const session = (id: string, title: string) => ({
  provider: "claude-code",
  account: "first",
  id,
  title,
  updated_at: "2026-01-02T03:04:05+00:00",
  message_count: 3,
});

/**
 * Mount the dialog with a fake backend.
 *
 * Args:
 *   answers: The status and body of each request, in order.
 */
async function mount(answers: Array<[number, unknown]>) {
  const requests: Array<{ url: string; body: unknown }> = [];
  globalThis.fetch = async (input, init) => {
    requests.push({ url: String(input), body: init?.body ? JSON.parse(String(init.body)) : null });
    const [status, body] = answers.shift()!;
    return new Response(JSON.stringify(body), { status });
  };
  let closed = 0;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(<SessionImportDialog folder="/work/my app" onClose={() => (closed += 1)} />);
  });
  await settle();
  return {
    requests,
    closed: () => closed,
    boxes: () => [...document.body.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')],
    submit: () => [...document.body.querySelectorAll<HTMLButtonElement>("button")].find((b) =>
      // The catalog gets the text later, so the key shows until then.
      ["Import", "agent.session_import.submit"].includes(b.textContent ?? ""),
    )!,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

const settle = () =>
  React.act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20));
  });

void test("only the picked session is imported, and the chat list reads itself again", async () => {
  let changed = 0;
  const count = () => (changed += 1);
  window.addEventListener("skynet:conversations-changed", count);
  const view = await mount([
    [200, { sessions: [session("one", "Fix login"), session("two", "")] }],
    [200, { imported: ["chat-1"] }],
  ]);

  assert.match(view.requests[0]!.url, /\/local\/cli-sessions\?path=%2Fwork%2Fmy\+app$/);
  assert.ok(document.body.textContent!.includes("Fix login"));
  assert.equal(view.boxes().length, 2);
  assert.equal(view.submit().disabled, true);
  assert.equal(view.requests.length, 1);

  await React.act(async () => view.boxes()[0]!.click());
  await React.act(async () => view.submit().click());
  await settle();

  assert.match(view.requests[1]!.url, /\/local\/cli-sessions\/import$/);
  assert.deepEqual(view.requests[1]!.body, {
    path: "/work/my app",
    sessions: [{ provider: "claude-code", account: "first", id: "one" }],
  });
  assert.equal(changed, 1);
  assert.equal(view.closed(), 1);
  window.removeEventListener("skynet:conversations-changed", count);
  await view.unmount();
});

void test("a failed import keeps the dialog and the picks", async () => {
  const view = await mount([
    [200, { sessions: [session("one", "Fix login")] }],
    [500, {}],
  ]);
  await React.act(async () => view.boxes()[0]!.click());
  await React.act(async () => view.submit().click());
  await settle();

  assert.equal(view.closed(), 0);
  assert.equal(view.boxes()[0]!.checked, true);
  assert.equal(view.submit().disabled, false);
  await view.unmount();
});

void test("a failed list can load again", async () => {
  const view = await mount([
    [400, {}],
    [200, { sessions: [session("one", "Fix login")] }],
  ]);
  assert.equal(view.boxes().length, 0);
  const retry = [...document.body.querySelectorAll<HTMLButtonElement>("button")].find(
    (button) => button.textContent === "Retry",
  )!;
  await React.act(async () => retry.click());
  await settle();

  assert.equal(view.boxes().length, 1);
  await view.unmount();
});

void test("with the engine in WSL the empty list says where a whole folder comes in", async () => {
  const view = await mount([[200, { sessions: [], whole_folder_only: true }]]);
  assert.ok(document.body.textContent!.includes(msg("agent.session_import.whole_folder")));
  assert.ok(!document.body.textContent!.includes(msg("agent.session_import.empty")));
  await view.unmount();
});

void test("an ACP CLI shows its plain name and lists its sessions only on a click", async () => {
  (dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
    apiUrl: "http://api.test",
    appVersion: "0",
    localMode: true,
  };
  const cli = (id: string, name: string, more: object = {}) => ({
    id,
    name,
    label: null,
    kind: "acp",
    installed: true,
    enabled: true,
    ...more,
  });
  const providers = [
    cli("claude-code", "Claude", { kind: "cli" }),
    cli("acp:cursor", "Cursor"),
    cli("acp:goose", "Goose"),
    cli("acp:absent", "Absent", { installed: false }),
  ];
  const asked: string[] = [];
  let sent: unknown = null;
  let gooseWorks = false;
  const deletes: unknown[] = [];
  let deleteWorks = false;
  globalThis.fetch = async (input, init) => {
    const url = new URL(String(input));
    if (url.pathname.endsWith("/providers")) return Response.json({ providers });
    if (url.pathname.endsWith("/import")) {
      sent = JSON.parse(String(init?.body));
      return Response.json({ imported: ["chat"] });
    }
    if (url.pathname.endsWith("/delete")) {
      deletes.push(JSON.parse(String(init?.body)));
      return deleteWorks ? Response.json({ deleted: true }) : Response.json({}, { status: 502 });
    }
    const provider = url.searchParams.get("provider");
    asked.push(provider ?? "");
    if (provider === "acp:goose")
      return gooseWorks ? Response.json({ sessions: [] }) : Response.json({}, { status: 502 });
    return Response.json({
      sessions: provider
        ? [
            { ...session("s1", "Fix login"), provider, message_count: 0 },
            { ...session("s2", "Old try"), provider, message_count: 0, can_delete: true },
          ]
        : [session("one", "First chat")],
    });
  };
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await React.act(async () => root.render(<SessionImportDialog folder="/work" onClose={() => {}} />));
  await settle();
  const button = (name: string) =>
    [...document.body.querySelectorAll<HTMLButtonElement>("button")].find((b) =>
      b.textContent?.endsWith(name),
    );
  const click = async (name: string) => {
    await React.act(async () => button(name)!.click());
    await settle();
  };
  const text = () => document.body.textContent ?? "";

  assert.deepEqual(asked, [""]);
  const names = [...document.body.querySelectorAll("button")].map((b) => b.textContent);
  assert.ok(button("Grok Build") && button("Goose"), names.join(", "));
  assert.ok(!button("Absent") && !button("Claude"));
  await click("Grok Build");
  assert.deepEqual(asked, ["", "acp:cursor"]);
  assert.match(text(), /First chat/);
  assert.match(text(), /Grok Build · /);
  assert.doesNotMatch(text(), /acp:|0 messages/);
  await click("Goose");
  assert.match(text(), /could not give its sessions|session_import\.failed_from/);
  gooseWorks = true;
  await click("Goose");
  assert.match(text(), /No sessions to import from|session_import\.none_from/);

  const boxes = [...document.body.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')];
  assert.equal(boxes.length, 3);
  await React.act(async () => boxes[1]!.click());
  await React.act(async () => boxes[2]!.click());
  // Only the session that its CLI can delete has the button, and it asks first.
  const bins = () => [...document.body.querySelectorAll<HTMLButtonElement>(`button[aria-label="${msg("agent.session_import.delete")}"]`)];
  assert.equal(bins().length, 1);
  await React.act(async () => bins()[0]!.click());
  await settle();
  assert.deepEqual(deletes, []);
  await click(msg("agent.session_import.delete"));
  assert.match(text(), /Old try/, "a failed delete keeps the session");
  deleteWorks = true;
  await click(msg("agent.session_import.delete"));
  assert.deepEqual(deletes.at(-1), { path: "/work", session: { provider: "acp:cursor", account: "first", id: "s2" } });
  assert.equal(deletes.length, 2);
  assert.doesNotMatch(text(), /Old try/);
  await click("Import");
  assert.deepEqual(sent, {
    path: "/work",
    sessions: [{ provider: "acp:cursor", account: "first", id: "s1" }],
  });
  await React.act(async () => root.unmount());
});
