// jiti runs this file: node --test cannot load .tsx (see engine-schedules.render.test.ts).
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, it } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";

import { PAIRED_ENV, READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { pairedMay } from "@/shared/lib/paired-may";
import type { ScheduledTaskInfo, ScheduledTaskList } from "@/features/local-engine/types";

// A shared module reaches a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
dom.window.setInterval = ((f: () => void, ms?: number) =>
  globalThis.setInterval(f, ms)) as unknown as typeof dom.window.setInterval;
dom.window.clearInterval = ((id: number) =>
  globalThis.clearInterval(id)) as unknown as typeof dom.window.clearInterval;
const matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
dom.window.matchMedia = matchMedia as never;
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  CustomEvent: dom.window.CustomEvent,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  NodeFilter: dom.window.NodeFilter,
  Node: dom.window.Node,
  Element: dom.window.Element,
  DocumentFragment: dom.window.DocumentFragment,
  customElements: dom.window.customElements,
  self: dom.window,
  MouseEvent: dom.window.MouseEvent,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IntersectionObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  matchMedia,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const at = "2026-12-30T08:00:00.000Z";
const task = (id: string, over: Partial<ScheduledTaskInfo> = {}): ScheduledTaskInfo => ({
  id,
  title: `Task ${id}`,
  prompt: "Look for errors",
  enabled: true,
  folder: "/work/app",
  chatId: null,
  destination: "new_thread",
  sendMode: "queue",
  workspace: { type: "worktree", baseRef: "main", startFromOrigin: true },
  model: { account: "codex", model: "gpt" },
  permissionMode: "full-access",
  interactionMode: "default",
  gateScript: null,
  rule: { type: "interval", everyMs: 900_000 },
  nextRunAt: at,
  lastRunAt: null,
  lastRunStatus: "never",
  lastRunError: null,
  createdInChatId: null,
  webhook: null,
  blocked: false,
  ...over,
});

const calls: Array<{ method: string; args: unknown[] }> = [];
const answers: Record<string, unknown> = {
  "models/listClis": [
    {
      account: "codex",
      driver: "codex",
      installed: true,
      continuation: null,
      models: [{ id: "gpt", name: "GPT", isDefault: true, options: [] }],
    },
  ],
  "providers/list": [{ account: "codex", installed: true, signIn: "signed_in" }],
  "models/preferences": { defaultModel: null, favorites: [] },
};
let refused: string | null = null;
let engine: "ready" | "off" = "ready";
let broken = false;
/** Why a linked computer does not answer. */
let linkDown: string | null = null;
let lines: ReadableStreamDefaultController<Uint8Array> | null = null;
let tasks: ScheduledTaskInfo[] = [];
let connectLine: unknown = null;
const encode = new TextEncoder();
const send = () =>
  lines?.enqueue(
    encode.encode(
      `${JSON.stringify({ type: "value", value: { tasks, timeZone: "UTC" } satisfies ScheduledTaskList })}\n`,
    ),
  );
const push = (next: ScheduledTaskInfo[]) => {
  tasks = next;
  send();
};
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const pathname = new URL(String(input)).pathname.replace(/^\/_api/, "");
  if (pathname === "/local/engine/status") return json({ state: engine });
  if (pathname.endsWith("/chat-schedules")) return json([]);
  if (!pathname.startsWith("/local/engine/")) return json({ items: [], schedules: [], branches: [] });
  const method = pathname.split("/").slice(-2).join("/");
  const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
  calls.push({ method, args });
  if (engine === "off")
    return json({ detail: { code: "disconnected", message: "raw words", reason: "off" } }, 503);
  if (linkDown && method.startsWith("linkedSchedules/"))
    return json({ code: "refused", message: "raw words", reason: linkDown }, 409);
  if (method === "schedules/watch" || method === "linkedSchedules/watch") {
    if (broken) return json({ detail: { code: "failed", message: "raw words" } }, 500);
    return new Response(
      new ReadableStream<Uint8Array>({
        start(controller) {
          lines = controller;
          send();
        },
        cancel() {
          lines = null;
        },
      }),
    );
  }
  if (method === "connect/watch" && connectLine)
    return new Response(
      new ReadableStream<Uint8Array>({
        start: (controller) =>
          controller.enqueue(encode.encode(`${JSON.stringify({ type: "value", value: connectLine })}\n`)),
      }),
    );
  if (method === refused) return json({ detail: { code: "refused", message: "raw words" } }, 409);
  return json({ result: answers[method] ?? null });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
await import("@/shared/ui/agent/message-markdown");
const { msg } = await import("@/shared/lib/messages");
const { toast } = await import("react-toastify");
const toasts: string[] = [];
for (const kind of ["error", "success"] as const)
  toast[kind] = ((content: unknown) => {
    toasts.push(String(content));
    return "";
  }) as typeof toast.error;
const { CHAT_MODE_LABEL } = await import("@/shared/lib/chat-mode");
const { SchedulesDialog } = await import("../SchedulesDialog");
const { ScheduleStrip } = await import("../ScheduleStrip");
const { default: LinkedSchedules } = await import("../../linked-schedules");
const { linkedProblemText } = await import("@/features/computer-links/linked-chats");
const { EngineError } = await import("@/features/local-engine");

const text = (key: string) => msg(key as never);
const roots: Array<() => Promise<void>> = [];
after(() => dom.window.close());
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  calls.length = 0;
  toasts.length = 0;
  tasks = [];
  refused = null;
  engine = "ready";
  broken = false;
  linkDown = null;
});

async function show(node: React.ReactNode): Promise<void> {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () =>
    root.render(<AppRouterContext.Provider value={{ push() {} } as never}>{node}</AppRouterContext.Provider>),
  );
  roots.push(async () => {
    await act(async () => root.unmount());
    host.remove();
  });
}
async function until(check: () => unknown, what: string): Promise<void> {
  for (let i = 0; i < 200 && !check(); i++)
    await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
  assert.ok(check(), `${what}\n${calls.map((c) => c.method).join(" ")}\n${document.body.textContent}`);
}
const row = (id: string) => document.querySelector<HTMLElement>(`[data-task="${id}"]`);
const button = (label: string, within: ParentNode = document) =>
  [...within.querySelectorAll<HTMLButtonElement>("button")].find((each) => each.textContent!.trim() === label);
const runButton = (id: string) =>
  row(id)!.querySelector<HTMLElement>(`[aria-label="${msg("continuous_tab.run_now")}"]`);
const click = async (element: HTMLElement | null | undefined) => {
  assert.ok(element);
  await act(async () => element.click());
};
const type = (label: string, value: string) => {
  const id = [...document.querySelectorAll("label")].find((each) => each.textContent!.trim() === label)?.htmlFor;
  const field = document.getElementById(id ?? "") as HTMLInputElement | HTMLTextAreaElement | null;
  assert.ok(field, label);
  return act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value")!.set!.call(field, value);
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
};
const sent = (method: string) => calls.filter((each) => each.method === `schedules/${method}`).map((c) => c.args);
const opened: string[] = [];
const dialog = (source: "local" | "hosted" = "local") => (
  <SchedulesDialog open onOpenChange={() => {}} source={source} onOpenChat={(id) => opened.push(id)} />
);

void it("lists the engine's tasks and follows the stream", async () => {
  tasks = [task("a"), task("b", { destination: "continue", chatId: "chat-9" })];
  await show(dialog());
  await until(() => row("a") && row("b"), "both tasks show");
  await act(async () => push([task("b", { title: "New name", destination: "continue", chatId: "chat-9" })]));
  await until(() => !row("a") && row("b")!.textContent!.includes("New name"), "the list follows");
  await click(button(msg("chat_schedule.open_chat"), row("b")!));
  assert.equal(opened.length, 1);
  assert.match(opened[0]!, /chat-9/);
});

void it("pauses, runs and deletes a task, and says when the engine refuses", async () => {
  tasks = [task("a")];
  await show(dialog());
  await until(() => row("a"), "the task shows");
  await click(row("a")!.querySelector<HTMLElement>('[role="switch"]'));
  await until(() => toasts.length === 1, "it says the result");
  assert.deepEqual(sent("setEnabled"), [["a", false]]);
  assert.equal(toasts[0], msg("continuous_tab.toast.paused"));

  await click(runButton("a"));
  await until(() => sent("runNow").length === 1, "it runs");
  assert.deepEqual(sent("runNow"), [["a"]]);
  await until(() => toasts.length === 2, "it says so");

  refused = "schedules/setEnabled";
  await click(row("a")!.querySelector<HTMLElement>('[role="switch"]'));
  await until(() => toasts.length === 3, "it says the failure");
  assert.ok(!toasts.join().includes("raw words"));
  assert.notEqual(toasts[2], msg("continuous_tab.toast.paused"));

  const remove = () => button(msg("continuous_tab.delete"), row("a")!) ??
    row("a")!.querySelector<HTMLElement>(`[aria-label="${msg("continuous_tab.delete")}"]`);
  await click(remove());
  assert.deepEqual(sent("remove"), [], "the first click only asks");
  await click(button(msg("continuous_tab.delete.confirm"), row("a")!));
  await until(() => sent("remove").length === 1, "it deletes");
  assert.deepEqual(sent("remove"), [["a"]]);
});

void it("the tasks of a linked computer change there, and nothing goes to this computer", async () => {
  tasks = [task("a", { destination: "continue", chatId: "link:env-a:t1" })];
  const chats: string[] = [];
  await show(<LinkedSchedules environmentId="env-a" name="Studio" onOpenChat={(id) => chats.push(id)} />);
  await until(() => row("a"), "the task shows");
  assert.match(document.body.textContent!, /Runs only while Skynet is open on Studio/);
  await click(row("a")!.querySelector<HTMLElement>('[role="switch"]'));
  await until(() => toasts.length === 1, "it says the result");
  await click(runButton("a"));
  await until(() => toasts.length === 2, "it runs");
  await click(button(msg("chat_schedule.open_chat"), row("a")!));
  assert.deepEqual(chats, ["link:env-a:t1"]);
  assert.deepEqual(calls.filter((each) => !each.method.endsWith("/watch")), [
    { method: "linkedSchedules/setEnabled", args: ["env-a", "a", false] },
    { method: "linkedSchedules/runNow", args: ["env-a", "a"] },
  ]);

  linkDown = "offline";
  await click(runButton("a"));
  await until(() => toasts.length === 3, "it says why it did not run");
  assert.equal(toasts[2], msg("computer_links.chats.problem.offline"));
  linkDown = "import_unfinished";
  await click(runButton("a"));
  await until(() => toasts.length === 4, "it says that the import is not finished");
  assert.match(toasts[3]!, /import of this chat is not finished/);
});

const page = dom.window as unknown as { __APP_ENV__: Record<string, unknown> };
/** Shows the page as a browser that used a pairing link with these scopes. */
async function asPaired(pairedScopes: string, run: () => Promise<void>) {
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = { ...PAIRED_ENV, pairedScopes };
  try {
    await run();
    const refusedCalls = calls.map(({ method }) => method).filter((method) => !pairedMay(`POST /local/engine/v1/${method}`));
    assert.deepEqual(refusedCalls, [], "the backend refuses none of the calls");
  } finally {
    while (roots.length) await roots.pop()!();
    page.__APP_ENV__ = before;
  }
}
const linkedList = () => <LinkedSchedules environmentId="env-a" name="Studio" onOpenChat={() => {}} />;

void it("a paired browser that only reads sees the tasks and no way to change one", async () => {
  for (const [list, scopes] of [
    [dialog, READ_ONLY_ENV.pairedScopes],
    [linkedList, `${READ_ONLY_ENV.pairedScopes} access:read`],
  ] as const)
    await asPaired(scopes, async () => {
      tasks = [task("a"), task("hook", { rule: { type: "webhook" } as never })];
      await show(list());
      await until(() => row("a"), "the task shows");
      assert.equal(row("a")!.querySelector<HTMLButtonElement>('[role="switch"]')!.disabled, true);
      assert.ok(!runButton("a") && !runButton("hook"));
      for (const key of ["continuous_tab.schedule.edit", "continuous_tab.delete", "engine_schedule.deliveries", "engine_schedule.new_title"])
        assert.ok(!button(text(key)), key);
    });
});

void it("a paired browser without the terminal runs a task, but cannot write one", async () => {
  await asPaired("orchestration:read orchestration:operate access:read", async () => {
    tasks = [task("a")];
    await show(linkedList());
    await until(() => row("a"), "the task shows");
    assert.ok(!button(text("continuous_tab.schedule.edit")) && !button(text("engine_schedule.new_title")));
    await click(runButton("a"));
    await until(() => toasts.length === 1, "it runs");
  });
});

void it("a paired browser without the terminal gives a webhook a new address, and changes nothing else of it", async () => {
  for (const [list, group] of [
    [dialog, "schedules"],
    [linkedList, "linkedSchedules"],
  ] as const)
    await asPaired("orchestration:read orchestration:operate access:read", async () => {
      calls.length = 0;
      tasks = [
        task("h", {
          rule: { type: "webhook", signature: null, maxAgeMinutes: null, dedupe: {}, filters: [] },
          webhook: { url: "http://127.0.0.1:1/api/hooks/h/t", public: false, hasSecret: false },
        }),
      ];
      await show(list());
      await until(() => row("h"), "the task shows");
      await click(button(text("continuous_tab.schedule.edit"), row("h")!));
      const rotate = text("engine_schedule.webhook.rotate");
      await until(() => button(rotate), "the button shows");
      assert.ok(!document.querySelector("form") && !button(text("continuous_tab.schedule.save")), "nothing to save");
      await click(button(rotate));
      await click(button(rotate));
      await until(() => calls.some(({ method }) => method === `${group}/rotateWebhook`), "it asks for a new address");
    });
});

void it("each reason of a linked computer has its own words", () => {
  const unknown = linkedProblemText(new EngineError("refused", "raw words"));
  for (const reason of ["offline", "not_linked", "old_app", "needs_full_access", "import_unfinished", "no_project", "no_worktree"]) {
    assert.notEqual(linkedProblemText(new EngineError("refused", "raw words", reason)), unknown, reason);
  }
});

void it("the editor of a linked computer takes its folders and models from there", async () => {
  tasks = [task("a")];
  answers["linkedSchedules/choices"] = {
    clis: answers["models/listClis"],
    accounts: answers["providers/list"],
    folders: ["/work/app", "/work/other"],
    chats: [],
  };
  answers["linkedSchedules/branches"] = [
    { name: "main", isRemote: false, current: true, isDefault: true, worktreePath: null },
  ];
  await show(<LinkedSchedules environmentId="env-a" name="Studio" onOpenChat={() => {}} />);
  await until(() => row("a"), "the task shows");
  await click(button(msg("continuous_tab.schedule.edit"), row("a")!));
  await until(() => calls.some((each) => each.method === "linkedSchedules/branches"), "it reads the branches");
  assert.deepEqual(calls.find((each) => each.method === "linkedSchedules/branches")!.args, ["env-a", "/work/app"]);
  await type(text("engine_schedule.name"), "Better name");
  await act(async () => {
    document.querySelector("form")!.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
  });
  await until(() => calls.some((each) => each.method === "linkedSchedules/save"), "it saves there");
  const [env, draft] = calls.find((each) => each.method === "linkedSchedules/save")!.args as [string, { title: string }];
  assert.deepEqual([env, draft.title], ["env-a", "Better name"]);
  assert.ok(!calls.some((each) => /^(schedules|models|providers)\//.test(each.method)), "this computer is not asked");
});

void it("a linked computer that does not answer says why, and a retry loads the tasks", async () => {
  linkDown = "offline";
  tasks = [task("a")];
  await show(<LinkedSchedules environmentId="env-a" name="Studio" onOpenChat={() => {}} />);
  const why = msg("computer_links.chats.problem.offline");
  await until(() => document.body.textContent!.includes(why), "it says why");
  assert.ok(!document.body.textContent!.includes("raw words"));
  linkDown = null;
  await click(button(msg("notifications.retry")) ?? document.querySelector<HTMLElement>("button"));
  await until(() => row("a"), "the task shows");
});

void it("a new task with no text says what is missing, and sends nothing", async () => {
  await show(dialog());
  await until(() => document.body.textContent!.includes(text("engine_schedule.template.tests")), "the templates show");
  await click(button(text("engine_schedule.new_title")));
  await until(() => document.querySelector("form"), "the editor opens");
  const form = document.querySelector("form")!;
  const submit = () =>
    act(async () => {
      form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
    });
  await submit();
  await until(() => document.querySelector('[role="alert"]'), "it says what is missing");
  assert.equal(document.querySelector('[role="alert"]')!.textContent, text("engine_schedule.problem.incomplete"));
  assert.deepEqual(sent("save"), []);
});

void it("edits a task, and keeps what the engine does not show as text", async () => {
  tasks = [task("a", { gateScript: "exit 0" })];
  await show(dialog());
  await until(() => row("a"), "the task shows");
  await click(button(msg("continuous_tab.schedule.edit"), row("a")!));
  await until(() => document.querySelector("form"), "the editor opens");
  await type(text("engine_schedule.name"), "Better name");
  // Another window changes the prompt while this editor is open.
  await act(async () => push([task("a", { gateScript: "exit 0", prompt: "Changed there" })]));
  await until(() => document.querySelector("textarea")!.value === "Changed there", "the editor follows");
  await act(async () => {
    document.querySelector("form")!.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
  });
  await until(() => sent("save").length === 1, "it saves");
  assert.deepEqual(sent("save")[0], [
    {
      id: "a",
      title: "Better name",
      prompt: "Changed there",
      enabled: true,
      folder: "/work/app",
      chatId: null,
      destination: "new_thread",
      sendMode: "queue",
      workspace: { type: "worktree", baseRef: "main", startFromOrigin: true },
      model: { account: "codex", model: "gpt" },
      permissionMode: "full-access",
      interactionMode: "default",
      gateScript: "exit 0",
      rule: { type: "interval", everyMs: 900_000 },
    },
  ]);
  await until(() => !document.querySelector("form"), "the editor closes");
});

void it("keeps the editor open when its task goes away, and does not make it again", async () => {
  tasks = [task("a")];
  await show(dialog());
  await until(() => row("a"), "the task shows");
  await click(button(msg("continuous_tab.schedule.edit"), row("a")!));
  await until(() => document.querySelector("form"), "the editor opens");
  await act(async () => push([]));
  await until(
    () => document.querySelector('[role="alert"]')?.textContent === text("engine_schedule.problem.gone"),
    "it says that the task is gone",
  );
  await act(async () => {
    document.querySelector("form")!.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
  });
  assert.deepEqual(sent("save"), []);
});

void it("an address that works from outside says so, and what happens while this computer is offline", async () => {
  tasks = [
    task("h", {
      rule: { type: "webhook", signature: null, maxAgeMinutes: null, dedupe: {}, filters: [] },
      webhook: { url: "https://relay.example.test/v1/hooks/e/h/t", public: true, hasSecret: false },
    }),
  ];
  connectLine = { configured: true, link: { holdWebhooks: true } };
  try {
    await show(dialog());
    await until(() => row("h"), "the task shows");
    await click(button(msg("continuous_tab.schedule.edit"), row("h")!));
    await until(() => document.body.textContent!.includes(text("t3_connect.webhook.held")), "the hold shows");
    assert.ok(document.body.textContent!.includes(text("t3_connect.webhook.public")));
    assert.ok(!document.body.textContent!.includes(text("engine_schedule.webhook.local_only")));
  } finally {
    connectLine = null;
  }
});

void it("shows what a webhook got", async () => {
  tasks = [
    task("h", {
      rule: { type: "webhook", signature: null, maxAgeMinutes: null, dedupe: {}, filters: [] },
      webhook: { url: "http://127.0.0.1:1/api/hooks/h/t", public: false, hasSecret: false },
    }),
  ];
  const delivery = {
    id: "d1",
    receivedAt: at,
    method: "POST",
    outcome: "ran",
    signatureVerified: false,
    missingFields: [],
    error: null,
  };
  answers["schedules/deliveries"] = [delivery];
  answers["schedules/delivery"] = {
    ...delivery,
    headers: { "x-id": "7" },
    query: "",
    body: "the body",
    bodyTruncated: false,
    prompt: "Handle the body",
    waits: false,
  };
  await show(dialog());
  await until(() => row("h"), "the task shows");
  assert.equal(runButton("h"), null);
  await click(button(text("engine_schedule.deliveries"), row("h")!));
  await until(() => document.body.textContent!.includes("POST"), "the request shows");
  await click([...document.querySelectorAll("button")].find((each) => each.textContent!.includes("POST")));
  await until(() => document.body.textContent!.includes("the body"), "its content shows");
  assert.deepEqual(sent("delivery"), [["h", "d1"]]);
});

void it("a failed read can be tried again", async () => {
  broken = true;
  await show(dialog());
  await until(() => document.body.textContent!.includes(msg("chat_schedule.load_failed")), "it says so");
  assert.ok(!document.body.textContent!.includes("raw words"));
  broken = false;
  tasks = [task("a")];
  await click(button(msg("shared.retry" as never)) ?? [...document.querySelectorAll("button")].find((b) => /again|retry/i.test(b.textContent!)));
  await until(() => row("a"), "the task shows");
});

void it("shows a chat's own tasks above its messages", async () => {
  tasks = [task("mine", { createdInChatId: "chat-1" }), task("other")];
  await show(<ScheduleStrip conversationId="chat-1" streaming={false} onOpenChat={() => {}} />);
  await until(() => document.body.textContent!.includes("Task mine"), "its task shows");
  assert.ok(!document.body.textContent!.includes("Task other"));
});

void it("a hosted list never asks the engine", async () => {
  tasks = [task("a")];
  await show(dialog("hosted"));
  await until(() => document.body.textContent!.includes(msg("chat_schedule.empty")), "the hosted list shows");
  assert.deepEqual(sent("watch"), []);
  assert.equal(row("a"), null);
});

const NO_WEBHOOKS = {
  organization: "Acme",
  supportUrl: null,
  values: {},
  limits: { webhookTasks: false },
  lockedSettings: [],
};
const denial = () => msg("managed_policy.webhook_tasks", { organization: "Acme" });
const denialWithFix = () => msg("managed_policy.webhook_task_fix", { organization: "Acme" });
// The select scrolls to its picked option; jsdom has no layout.
dom.window.Element.prototype.scrollIntoView = () => undefined;
const openWhen = async (label = "engine_schedule.when") => {
  const id = [...document.querySelectorAll("label")].find(
    (each) => each.textContent!.trim() === text(label),
  )!.htmlFor;
  await act(async () =>
    document
      .getElementById(id)!
      .dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true })),
  );
};
const whenOption = (mode: string) =>
  [...document.querySelectorAll<HTMLElement>('[role="option"]')].find(
    (each) => each.textContent!.trim() === text(`engine_schedule.when.${mode}`),
  );

void it("a policy without webhook tasks turns that choice off and says who did it", async () => {
  answers["managedPolicy/get"] = NO_WEBHOOKS;
  try {
    tasks = [task("a")];
    await show(dialog());
    await until(() => row("a"), "the task shows");
    await click(button(msg("continuous_tab.schedule.edit"), row("a")!));
    await until(() => document.body.textContent!.includes(denial()), "the policy shows");
    await openWhen();
    await until(() => whenOption("webhook"), "the choices show");
    assert.equal(whenOption("webhook")!.getAttribute("aria-disabled"), "true");
    assert.equal(whenOption("once")!.getAttribute("aria-disabled"), null);
  } finally {
    delete answers["managedPolicy/get"];
  }
});

void it("a webhook task under that policy saves only when it is off", async () => {
  answers["managedPolicy/get"] = NO_WEBHOOKS;
  try {
    tasks = [
      task("h", {
        rule: { type: "webhook", signature: null, maxAgeMinutes: null, dedupe: {}, filters: [] },
        webhook: { url: "http://127.0.0.1:1/api/hooks/h/t", public: false, hasSecret: false },
      }),
    ];
    await show(dialog());
    await until(() => row("h"), "the task shows");
    await click(button(msg("continuous_tab.schedule.edit"), row("h")!));
    await until(() => document.body.textContent!.includes(denialWithFix()), "the policy shows the way out");
    const form = document.querySelector("form")!;
    const url = () => document.body.innerHTML.includes("/api/hooks/h/t");
    const save = () => button(msg("continuous_tab.schedule.save"), form)!;
    assert.equal(url(), false, "the webhook fields hide");
    assert.equal(save().disabled, true);
    await act(async () => {
      form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
    });
    assert.deepEqual(sent("save"), []);
    // The last switch of the editor is the task's own.
    await click([...form.querySelectorAll<HTMLElement>('[role="switch"]')].at(-1));
    assert.equal(url(), true, "a task that is off keeps its fields for a fix");
    assert.equal(save().disabled, false);
    await click(save());
    await until(() => sent("save").length === 1, "it saves");
  } finally {
    delete answers["managedPolicy/get"];
  }
});

void it("a policy limit lowers the permission of a task, and the choice shows it", async () => {
  answers["managedPolicy/get"] = { ...NO_WEBHOOKS, limits: { maxRuntimeMode: "auto-accept-edits" } };
  try {
    tasks = [task("a", { permissionMode: "full-access" })];
    await show(dialog());
    await until(() => row("a"), "the task shows");
    await click(button(msg("continuous_tab.schedule.edit"), row("a")!));
    const form = document.querySelector("form")!;
    const field = () =>
      [...form.querySelectorAll("label")].find(
        (each) => each.textContent!.trim() === text("engine_schedule.permission"),
      )!.htmlFor;
    await until(
      () => document.getElementById(field())!.textContent!.includes(CHAT_MODE_LABEL.auto_accept_edits()),
      "the lower mode shows",
    );
    await openWhen("engine_schedule.permission");
    await until(() => document.querySelector('[role="option"]'), "the choices show");
    assert.equal(document.querySelectorAll('[role="option"]').length, 2);
    await click(document.querySelectorAll<HTMLElement>('[role="option"]')[1]);
    await click(button(msg("continuous_tab.schedule.save"), form));
    await until(() => sent("save").length === 1, "it saves");
    assert.equal((sent("save")[0]![0] as { permissionMode: string }).permissionMode, "auto-accept-edits");
  } finally {
    delete answers["managedPolicy/get"];
  }
});

void it("the first folder brings the chat of the task back", async () => {
  let picked = "/work/other";
  const readers = new Set<unknown>();
  const pickFolder = async (_start: unknown, reader: unknown) => (readers.add(reader), picked);
  Object.assign(window, { skynetDesktop: { pickFolder } });
  try {
    tasks = [task("b", { destination: "continue", chatId: "chat-9" })];
    await show(dialog());
    await until(() => row("b"), "the task shows");
    await click(button(msg("continuous_tab.schedule.edit"), row("b")!));
    const form = document.querySelector("form")!;
    const firstRun = () => form.textContent!.includes(text("engine_schedule.destination.first_run"));
    const pick = () => click(form.querySelector<HTMLElement>(`[aria-label="${msg("agent.workspace.choose_folder")}"]`));
    assert.equal(firstRun(), false);
    picked = "\\\\wsl.localhost\\Ubuntu\\home\\me\\app";
    await pick();
    await until(() => toasts.includes(msg("computer_links.wsl.windows_folder")), "a Linux folder is refused");
    assert.equal(firstRun(), false);
    picked = "/work/other";
    await pick();
    await until(firstRun, "another folder starts with a new chat");
    picked = "/work/app";
    await pick();
    await until(() => !firstRun(), "the chat of the task shows again");
    await click(button(msg("continuous_tab.schedule.save"), form));
    await until(() => sent("save").length === 1, "it saves");
    assert.equal((sent("save")[0]![0] as { chatId: string }).chatId, "chat-9");
    assert.deepEqual([...readers], ["engine"]);
  } finally {
    Reflect.deleteProperty(window, "skynetDesktop");
  }
});

const { TaskModelMenu } = await import("./TaskModelMenu");
const choice = (id: string, isDefault = false) => ({ id, label: id, isDefault });
const taskOptions = [
  { id: "effort", label: "Effort", type: "select", choices: [choice("low"), choice("high", true)] },
  { id: "contextWindow", label: "Context window", type: "select", choices: [choice("200k", true), choice("1m")] },
];
const claude = (account: string, models: string[]) => ({
  account,
  driver: "claudeAgent",
  installed: true,
  continuation: null,
  models: models.map((id, at) => ({ id, name: id, isDefault: at === models.length - 1, options: taskOptions })),
});
/** Shows the model menu of a task with two Claude accounts, and gives the choice of now. */
async function showModel() {
  type Menu = React.ComponentProps<typeof TaskModelMenu>;
  let now: Menu["model"] = {
    account: "claudeAgent",
    model: "claude-opus",
    options: { effort: "high", contextWindow: "1m" },
  };
  const lists = {
    clis: [claude("claudeAgent", ["claude-opus", "claude-sonnet"]), claude("claudeAgent-2", ["claude-haiku", "claude-sonnet"])],
    accounts: [],
  } as unknown as Menu["lists"];
  const names = new Map([["claudeAgent", "First"], ["claudeAgent-2", "Second"]]);
  function Harness() {
    const [model, setModel] = React.useState(now);
    return (
      <TaskModelMenu
        lists={lists}
        retry={() => {}}
        names={names}
        model={model}
        onChange={(next) => {
          now = next;
          setModel(next);
        }}
      />
    );
  }
  await show(<Harness />);
  return () => now;
}

void it("a new effort keeps the other options of the model", async () => {
  const model = await showModel();
  await act(async () =>
    document
      .querySelector(`[aria-label="${text("agent.model_menu.label")}"]`)!
      .dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })),
  );
  await until(() => document.querySelector('[role="slider"]'), "the effort shows");
  await act(async () => {
    document
      .querySelector('[role="slider"]')!
      .dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
  });
  await until(() => model()!.options?.effort === "low", "the effort changes");
  assert.deepEqual(model(), {
    account: "claudeAgent",
    model: "claude-opus",
    options: { effort: "low", contextWindow: "1m" },
  });
});

void it("another account starts with a model that it has, and with that model's own options", async () => {
  const model = await showModel();
  await act(async () =>
    document
      .querySelector(`[aria-label="${text("engine_schedule.account")}"]`)!
      .dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true })),
  );
  await until(() => document.querySelector('[role="option"]'), "the accounts show");
  await click([...document.querySelectorAll<HTMLElement>('[role="option"]')].find((each) => each.textContent === "Second"));
  assert.deepEqual(model(), { account: "claudeAgent-2", model: "claude-sonnet" });
});

void it("a new webhook address needs a second press, and a refusal says so", async () => {
  tasks = [
    task("h", {
      rule: { type: "webhook", signature: null, maxAgeMinutes: null, dedupe: {}, filters: [] },
      webhook: { url: "http://127.0.0.1:1/api/hooks/h/t", public: false, hasSecret: false },
    }),
  ];
  await show(dialog());
  await until(() => row("h"), "the task shows");
  await click(button(msg("continuous_tab.schedule.edit"), row("h")!));
  const rotate = text("engine_schedule.webhook.rotate");
  await until(() => button(rotate), "the button shows");
  await click(button(rotate));
  assert.ok(document.body.textContent!.includes(text("engine_schedule.webhook.rotate_note")));
  assert.deepEqual(sent("rotateWebhook"), []);
  refused = "schedules/rotateWebhook";
  await click(button(rotate));
  await until(() => toasts.length, "the refusal shows");
  assert.deepEqual(toasts, [text("chat_schedule.action_failed")]);
  assert.ok(document.body.textContent!.includes(text("engine_schedule.webhook.rotate_note")));
  refused = null;
  await click(button(rotate));
  await until(
    () => !document.body.textContent!.includes(text("engine_schedule.webhook.rotate_note")),
    "the question goes away",
  );
  assert.equal(sent("rotateWebhook").length, 2);
  assert.ok(calls.filter(({ method }) => method === "schedules/rotateWebhook").every(({ args }) => args[0] === "h"));
});
