/*
 * Mounts the question card with the files of its answers in jsdom.
 * input-files.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * NODE_OPTIONS="--require ./scripts/test-preload.cjs" JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { AskAnswer } from "@/shared/ui/agent/types";

import type { UserInputRequestPayload } from "../lib/types";

// The question picker's imports reach a stylesheet that Node cannot load.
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
  HTMLButtonElement: dom.window.HTMLButtonElement,
  Element: dom.window.Element,
  SVGElement: dom.window.SVGElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
  MutationObserver: dom.window.MutationObserver,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://api.test", appVersion: "0", localMode: true };

/** The answer of each upload, in order; a name in `held` waits for its release. */
const held = new Map<string, () => void>();
const hold = new Set<string>();
let deleted: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  if (init?.method === "DELETE") {
    deleted.push(String(input).split("/").pop()!);
    return new Response(null, { status: 204 });
  }
  const form = init?.body as FormData;
  const { name } = form.get("file") as File;
  if (hold.has(name)) await new Promise<void>((resolve) => held.set(name, resolve));
  if (name.startsWith("bad")) return Response.json({ detail: "no" }, { status: 500 });
  return Response.json({ id: `id-${name}`, name, kind: form.get("original") === "true" ? "document" : "image" });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { toast } = await import("react-toastify");
const { msg } = await import("@/shared/lib/messages");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { UserInputCard } = await import("./UserInputCard");
const { useInputFiles } = await import("../hooks/use-input-files");

const errors: unknown[] = [];
toast.error = ((content: unknown) => {
  errors.push(content);
  return "";
}) as typeof toast.error;

const roots = new Set<ReturnType<typeof createRoot>>();
beforeEach(() => {
  held.clear();
  hold.clear();
  deleted = [];
  errors.length = 0;
});
afterEach(async () => {
  for (const root of roots) await React.act(async () => root.unmount());
  roots.clear();
  document.body.replaceChildren();
});
after(() => dom.window.close());

const wait = (ms = 30) => React.act(() => new Promise<void>((r) => setTimeout(r, ms)));

const question = (id: string, extra = {}) => ({
  id,
  header: id,
  question: `${id}?`,
  options: [{ label: "Yes", description: "" }],
  multiSelect: false,
  ...extra,
});
const request = (...questions: Array<ReturnType<typeof question>>) =>
  ({ requestId: "r1", questions }) as unknown as UserInputRequestPayload;

type Files = ReturnType<typeof useInputFiles>;

async function mount(asked: UserInputRequestPayload, { open = true, late = false } = {}) {
  const sent: Array<{ answers: AskAnswer[]; attachments: Files["attachments"] }> = [];
  let files!: Files;
  let step = 0;
  function Chat() {
    const [state, setState] = React.useState({ answers: [] as AskAnswer[], step: 0 });
    const own = useInputFiles(asked, state.step, open);
    React.useEffect(() => {
      files = own;
      step = state.step;
    });
    return (
      <UserInputCard
        request={asked}
        late={late}
        answers={state.answers}
        step={state.step}
        files={own}
        onChange={(answers, next) => setState({ answers, step: next })}
        onSubmit={(answers) => sent.push({ answers, attachments: own.attachments })}
      />
    );
  }
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  roots.add(root);
  await React.act(async () => root.render(<TooltipProvider><Chat /></TooltipProvider>));
  const button = (label: string) =>
    [...container.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === label);
  return {
    container,
    sent,
    files: () => files,
    step: () => step,
    button,
    click: async (label: string) => {
      const found = button(label);
      assert.ok(found, label);
      await React.act(async () => found.click());
    },
    paste: async (pasted: File[], text = "") => {
      const event = new dom.window.Event("paste", { bubbles: true, cancelable: true });
      Object.assign(event, { clipboardData: { files: pasted, getData: () => text } });
      await React.act(async () => void container.querySelector("[role=group]")!.dispatchEvent(event));
    },
  };
}

const image = (name: string) => new File([new Uint8Array(3)], name, { type: "image/png" });
const text = (name: string) => new File(["hello"], name, { type: "text/plain" });
const submitLabel = () => msg("agent.input.submit_one");

void test("a pasted image and a file go with the answer once both are stored", async () => {
  hold.add("notes.txt");
  const view = await mount(request(question("a")));
  await view.paste([image("shot.png"), text("notes.txt")]);
  await wait();
  assert.ok(view.container.textContent?.includes("notes.txt"));
  assert.ok(view.container.textContent?.includes(msg("agent.media.uploading")));
  assert.equal(view.button(submitLabel())?.disabled, true);
  // A pick waits for the user to send it with the files.
  await view.click("Yes1");
  await wait(260);
  assert.deepEqual(view.sent, []);
  held.get("notes.txt")!();
  await wait();
  await view.click(submitLabel());
  assert.deepEqual(view.sent, [
    { answers: [{ picks: ["Yes"], other: "" }], attachments: { a: ["id-shot.png", "id-notes.txt"] } },
  ]);
  await React.act(async () => view.files().discard());
  assert.deepEqual(deleted.sort(), ["id-notes.txt", "id-shot.png"]);
  assert.deepEqual(view.files().attachments, {});
});

void test("a failed upload shows, holds the answer and keeps the pick until it is removed", async () => {
  const view = await mount(request(question("a")));
  await view.paste([text("bad.txt"), text("good.txt")]);
  await wait();
  await view.click("Yes1");
  assert.ok(view.container.textContent?.includes(msg("agent.media.upload_failed", { name: "bad.txt" })));
  assert.ok(view.container.textContent?.includes(msg("agent.media.remove_failed")));
  assert.equal(view.button(submitLabel())?.disabled, true);
  await React.act(async () => view.files().removeCard(0));
  await view.click(submitLabel());
  assert.deepEqual(view.sent, [
    { answers: [{ picks: ["Yes"], other: "" }], attachments: { a: ["id-good.txt"] } },
  ]);
});

void test("each question keeps its own files, and files alone answer it", async () => {
  const view = await mount(request(question("a"), question("b")));
  assert.equal(view.button(msg("agent.input.next"))?.disabled, true);
  await view.paste([image("one.png")]);
  await wait();
  await view.click(msg("agent.input.next"));
  assert.equal(view.step(), 1);
  assert.equal(view.container.querySelector("[data-testid=user-input-files]"), null);
  await view.paste([image("two.png")]);
  await wait();
  await view.click(msg("agent.input.submit_all"));
  assert.deepEqual(view.sent[0]?.attachments, { a: ["id-one.png"], b: ["id-two.png"] });
});

void test("one request takes 20 files over all its questions", async () => {
  const view = await mount(request(question("a"), question("b")));
  await view.paste(Array.from({ length: 19 }, (_, i) => image(`${i}.png`)));
  await wait();
  await view.click(msg("agent.input.next"));
  await view.paste([image("x.png"), text("y.txt")]);
  await wait();
  assert.deepEqual(errors, [msg("agent.media.too_many", { max: 20 })]);
  assert.deepEqual(view.files().attachments.b, ["id-x.png"]);
});

void test("the answer waits for a picture that the app still reads from the clipboard of Windows", async () => {
  const view = await mount(request(question("a")));
  let finish = (_png: Uint8Array) => {};
  const desktop = dom.window as unknown as { skynetDesktop?: unknown };
  desktop.skynetDesktop = { takeWslImagePaste: () => new Promise((resolve) => (finish = resolve)) };
  const event = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  Object.assign(event, { clipboardData: { files: [], types: [], getData: () => "" } });
  await React.act(async () => void view.container.querySelector("[role=group]")!.dispatchEvent(event));
  delete desktop.skynetDesktop;
  await view.click("Yes1");
  await wait(260);
  assert.equal(view.sent.length, 0);
  assert.equal(view.button(submitLabel())?.disabled, true);
  await React.act(async () => finish(new Uint8Array([137, 80, 78, 71])));
  await wait();
  await view.click(submitLabel());
  assert.deepEqual(view.sent[0]?.attachments, { a: ["id-image.png"] });
});

void test("text in the clipboard belongs to the composer", async () => {
  const view = await mount(request(question("a")));
  await view.paste([image("shot.png")], "words");
  assert.equal(view.files().attached.size, 0);
});

void test("only a waiting question of a local chat takes files", async () => {
  const label = msg("agent.input.attach");
  assert.ok((await mount(request(question("a")))).button(label));
  // A hosted chat, and a question its CLI no longer waits for.
  assert.equal((await mount(request(question("a")), { open: false })).button(label), undefined);
  // An MCP server's form.
  assert.equal((await mount(request(question("a", { skippable: true })))).button(label), undefined);
  assert.equal((await mount(request(question("a", { confirm: true })))).button(label), undefined);
});
