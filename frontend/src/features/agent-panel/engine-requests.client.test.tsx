/*
 * Mounts the open requests of a chat on another computer in jsdom, with a fake backend.
 * engine-requests.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { Module } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";
import type { ChatMessage } from "@/features/local-engine/types";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type * as Tooltip from "@/shared/ui/primitives/tooltip";
import type * as Requests from "./engine-requests";
import type * as InputFilesModule from "./hooks/use-input-files";
import type { UserInputRequestPayload } from "./lib/types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  HTMLElement: dom.window.HTMLElement,
  DocumentFragment: dom.window.DocumentFragment,
  HTMLInputElement: dom.window.HTMLInputElement,
  File: dom.window.File,
  FileReader: dom.window.FileReader,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  customElements: dom.window.customElements,
  HTMLButtonElement: dom.window.HTMLButtonElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  SVGElement: dom.window.SVGElement,
  KeyboardEvent: dom.window.KeyboardEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
// jsdom does not lay out or scroll.
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
dom.window.HTMLElement.prototype.scrollTo = () => {};
dom.window.matchMedia = globalThis.matchMedia;
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
/** New texts wait for the shared catalog until the orchestrator merges them. */
const newTexts: Record<string, { en: string }> = Object.assign(
  {},
  ...["wave5-P8"]
    .map((name) => `${process.cwd()}/../.engine-i18n/${name}.json`)
    .filter((path) => existsSync(path))
    .map((path) => JSON.parse(readFileSync(path, "utf8"))),
);
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = {
  ...buildActiveCatalog("en"),
  ...Object.fromEntries(Object.entries(newTexts).map(([key, text]) => [key, text.en])),
};
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://127.0.0.1", appVersion: "", localMode: true };

const root = `${process.cwd()}/src/`;
const jiti = createJiti(import.meta.url, {
  jsx: { runtime: "classic" },
  alias: { "@/": root },
  moduleCache: true,
});
function stub(id: string, exports: Record<string, unknown>, resolved = jiti.resolve(id)) {
  const module = new Module(resolved);
  module.exports = exports;
  module.loaded = true;
  jiti.cache[resolved] = module as (typeof jiti.cache)[string];
}

const toasts: string[] = [];
stub("react", React as unknown as Record<string, unknown>);
// The package has another file for `import` than for `require`.
stub(
  "react-toastify",
  { cssTransition: () => () => null, toast: { error: (message: string) => toasts.push(message), info: (message: string) => toasts.push(message) } },
  fileURLToPath(import.meta.resolve("react-toastify")),
);

// A turn of this computer asks the question "local".
let asks = true;
stub(
  "./lib/engine-turns",
  { engineChatOf: (id: string) => (id === "local" && asks ? "c1" : null) },
  jiti.resolve("./lib/engine-turns.ts"),
);

/** Skynet's backend: `answers` has the reply of each engine method. */
const calls: Array<{ method: string; args: unknown }> = [];
let answers: Record<string, () => Response> = {};
const refuse = (code: string, reason?: string) => () =>
  Response.json({ code, message: "raw engine text", ...(reason ? { reason } : {}) }, { status: 409 });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname.split("/local/engine/")[1] ?? "";
  if (path === "status") return Response.json({ state: "ready", message: null });
  const method = path.replace("v1/", "");
  const body = init?.body ? JSON.parse(String(init.body)) : null;
  calls.push({ method, args: body?.args ?? body });
  return answers[method]?.() ?? Response.json({ result: null, chatId: body?.chatId });
}) as typeof fetch;

const { act } = React;
const { createRoot } = await import("react-dom/client");
const { default: EngineRequests } = await jiti.import<typeof Requests>("./engine-requests.tsx");
const { useInputFiles } = await jiti.import<typeof InputFilesModule>("./hooks/use-input-files.ts");
const { TooltipProvider } = await jiti.import<typeof Tooltip>("@/shared/ui/primitives/tooltip");
const host = document.body.appendChild(document.createElement("div"));
let view: ReturnType<typeof createRoot>;
const settle = () => act(async () => void (await new Promise((done) => setTimeout(done, 300))));
const text = () => document.body.textContent ?? "";
const find = (name: string) =>
  [...document.querySelectorAll<HTMLElement>('button,[role="radio"],[role="checkbox"],[role="option"]')].find((each) =>
    (each.getAttribute("aria-label") ?? each.textContent ?? "").trim().replace(/^\d|\d$/g, "") === name,
  );
const press = async (name: string) => {
  const found = find(name);
  assert.ok(found, `no button "${name}" in: ${document.body.innerHTML.slice(0, 3000)}`);
  await act(async () => found.click());
  await settle();
};
const called = (method: string) => calls.filter((call) => call.method === method).map((call) => call.args);

const CHAT = "link:a:1";
type Frame = { event: string; data: Record<string, unknown> };
let working = true;
const show = async (...frames: Frame[]) => {
  const messages = [{ id: "m1", role: "assistant", text: "", frames }] as unknown as ChatMessage[];
  await act(async () =>
    view.render(
      <TooltipProvider>
        <EngineRequests chatId={CHAT} messages={messages} working={working} />
      </TooltipProvider>,
    ),
  );
  await settle();
};
const approval = (id: string): Frame => ({
  event: "pending_approval",
  data: { id, tool: "command", arguments: {}, native: true, kind: "command", detail: `run ${id}`, options: ["accept", "accept_for_session", "decline", "cancel"] },
});
const question: Frame = {
  event: "user_input_request",
  data: {
    request_id: "q1",
    questions: [
      { id: "color", header: "Color", question: "Which color?", multi_select: false, options: [{ label: "Red", description: "" }, { label: "Blue", description: "" }] },
    ],
  },
};

beforeEach(() => {
  calls.length = 0;
  toasts.length = 0;
  answers = {};
  working = true;
  view = createRoot(host);
});
afterEach(async () => act(async () => view.unmount()));
after(() => dom.window.close());

void test("only the requests that still wait show", async () => {
  await show(approval("a1"), approval("a2"), { event: "approval_resolved", data: { id: "a1", tool: "command", approved: true } });
  assert.ok(text().includes("run a2"), text());
  assert.ok(!text().includes("run a1"));
  await show(question, { event: "user_input_resolved", data: { request_id: "q1" } });
  assert.equal(text(), "");
});

void test("each answer to an approval goes to the other computer as its own decision", async () => {
  for (const [name, decision] of [["Approve", "accept"], ["Always allow in this chat", "accept_for_session"], ["Decline", "decline"], ["Cancel turn", "cancel"]] as const) {
    await show(approval(`a-${decision}`));
    await press(name);
    assert.deepEqual(called("movedChat/answerApproval").at(-1), [CHAT, { requestId: `a-${decision}`, decision }]);
    assert.ok(!text().includes(`run a-${decision}`), "the answered card goes away");
  }
  assert.deepEqual(toasts, []);
});

void test("cancel also stops a turn that goes on, and only then", async () => {
  await show(approval("a1"));
  await press("Decline");
  assert.deepEqual(called("movedChat/stop"), []);
  await show(approval("a2"));
  await press("Cancel turn");
  assert.deepEqual(called("movedChat/stop"), [[CHAT]]);
  working = false;
  await show(approval("a3"));
  await press("Cancel turn");
  assert.equal(called("movedChat/stop").length, 1);
  working = true;
  await show(approval("a4"));
  answers["movedChat/stop"] = refuse("internal");
  await press("Cancel turn");
  assert.deepEqual(toasts, ["The agent did not stop. Try again."]);
});

void test("a failed answer keeps the card, and an answer that came too late removes it", async () => {
  await show(approval("a1"));
  answers["movedChat/answerApproval"] = refuse("refused", "offline");
  await press("Approve");
  assert.ok(text().includes("run a1"));
  assert.deepEqual(toasts, ["The answer was not sent. Try again."]);
  answers["movedChat/answerApproval"] = refuse("not_found");
  await press("Approve");
  assert.ok(!text().includes("run a1"));
  assert.deepEqual(toasts.slice(1), ["The agent does not wait for this answer any more."]);
});

void test("the answer to a question goes to the other computer, and a remount shows an open question again", async () => {
  await show(question);
  assert.ok(text().includes("Which color?"), text());
  await act(async () => view.unmount());
  view = createRoot(host);
  await show(question);
  assert.ok(text().includes("Which color?"));
  await press("Blue");
  assert.deepEqual(called("movedChat/answerQuestion"), [[CHAT, { requestId: "q1", answers: { color: "Blue" } }]]);
  assert.ok(!text().includes("Which color?"));
});

const paste = async (files: File[]) => {
  const event = Object.assign(new dom.window.Event("paste", { bubbles: true, cancelable: true }), { clipboardData: { files, getData: () => "" } });
  await act(async () => void document.querySelector("[role=group]")!.dispatchEvent(event));
  await settle();
};
const sized = (name: string, type: string, size: number) => Object.defineProperty(new File(["x"], name, { type }), "size", { value: size });

void test("the files of an answer have T3's limits over all its questions, and go to the other computer", async () => {
  URL.createObjectURL = () => "blob:file";
  URL.revokeObjectURL = () => {};
  const MB = 1024 * 1024;
  const [color] = question.data.questions as object[];
  await show({ ...question, data: { request_id: "q2", questions: [color, { ...color, id: "why", question: "Why?" }] } });
  await paste([sized("over.zip", "application/zip", 2048 * MB + 1), sized("none.zip", "application/zip", 0)]);
  assert.deepEqual(toasts.splice(0), ["over.zip is larger than 2048 MB.", "none.zip is empty."]);
  await paste([
    new File(["dot"], "dot.png", { type: "image/png" }),
    ...Array.from({ length: 98 }, (_, index) => new File(["x"], `f${index}.zip`, { type: "application/zip" })),
  ]);
  assert.deepEqual(toasts, []);
  await press("Blue");
  await press("Next question");
  assert.ok(text().includes("Why?"));
  await paste([new File(["y"], "last.zip", { type: "application/zip" }), new File(["z"], "more.zip", { type: "application/zip" })]);
  assert.equal(toasts.splice(0).length, 1);
  assert.ok(text().includes("last.zip"));
  assert.ok(!text().includes("more.zip"));

  const stored = { type: "file", id: "stored", name: "f.zip", mimeType: "application/zip", sizeBytes: 1 };
  answers["movedChat/addFile"] = () => Response.json({ result: stored, chatId: CHAT });
  await press("Red");
  await press("Submit answers");
  for (let tries = 0; tries < 50 && called("movedChat/answerQuestion").length === 0; tries++) await settle();
  assert.equal(called("movedChat/addFile").length, 99);
  const [chat, answer] = called("movedChat/answerQuestion").at(-1) as [string, Record<string, unknown>];
  assert.equal(chat, CHAT);
  assert.deepEqual(answer, {
    requestId: "q2",
    answers: { color: "Blue", why: "Red" },
    attachments: { color: [{ name: "dot.png", mimeType: "image/png", data: btoa("dot") }] },
    uploads: { color: Array(98).fill(stored), why: [stored] },
  });
});

void test("a question of a chat on this computer has T3's limits too, and its files stay in the window", async () => {
  URL.createObjectURL = () => "blob:file";
  URL.revokeObjectURL = () => {};
  let files!: ReturnType<typeof useInputFiles>;
  const asked = (requestId: string) =>
    ({ requestId, questions: [{ id: "color", header: "", question: "Which?", options: [], multiSelect: false }] }) as unknown as UserInputRequestPayload;
  const Probe = ({ request }: { request: UserInputRequestPayload }) => {
    files = useInputFiles(request, 0, true);
    return null;
  };
  const local = asked("local");
  await act(async () => view.render(<Probe request={local} />));
  const MB = 1024 * 1024;
  await act(async () => files.attach!([sized("large.zip", "application/zip", 2048 * MB), sized("paper.pdf", "application/pdf", 60 * MB)]));
  await settle();
  assert.deepEqual(toasts, []);
  assert.deepEqual(calls, [], "nothing goes to Skynet's own store");
  assert.equal(files.cards.length, 2);
  assert.equal(files.originals.length, 1, "the viewer can show the PDF");
  assert.equal(files.attachments.color!.length, 2);
  await act(async () => files.removeCard(0));
  assert.deepEqual(files.cards.map(({ id }) => id), files.attachments.color);
  asks = false;
  await act(async () => view.render(<Probe request={{ ...local }} />));
  assert.equal(files.cards.length, 1, "the files stay on the card after the turn ends");
  await act(async () => files.discard());
  assert.deepEqual(files.attachments, {});
  const hosted = asked("hosted");
  await act(async () => view.render(<Probe request={hosted} />));
  await act(async () => files.attach!([sized("large.zip", "application/zip", 2048 * MB)]));
  await settle();
  assert.equal(toasts.splice(0).length, 1, "a question without the engine keeps the limits of Skynet's store");
});
