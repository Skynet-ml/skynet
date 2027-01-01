/*
 * Mounts the cards for what an agent asks for, and the `/secret` window, in jsdom with a fake engine.
 * agent-request-cards.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { AgentRequest } from "@/shared/ui/agent/types";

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
class NoObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
Object.assign(globalThis, {
  customElements: dom.window.customElements,
  matchMedia: (query: string) => ({
    matches: false,
    media: query,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
  }),
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLButtonElement: dom.window.HTMLButtonElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  ResizeObserver: NoObserver,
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
const env = { apiUrl: "http://api.test", appVersion: "0", localMode: true };
Object.assign(dom.window, { __APP_MESSAGES__: buildActiveCatalog("en"), __APP_ENV__: env });

/** Answers one engine method. A thrown body is the engine's refusal. */
type Answer = (...args: never[]) => unknown;
const engine = new Map<string, Answer>();
let calls: Array<[string, ...unknown[]]> = [];
let ready = false;
/** The Skynet team's inbox, or null when the app cannot reach it. */
let inbox:
  | ((body: { message: string; attachments: Array<{ label: string; content: string }> }, headers: Headers) => Response)
  | null = null;
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  if (inbox && String(input).endsWith("/local/hosted/feedback")) return inbox(JSON.parse(String(init?.body)), new Headers(init?.headers));
  if (ready && String(input).endsWith("/local/engine/status")) return Response.json({ state: "ready", message: null });
  const method = /\/local\/engine\/v1\/(\w+\/\w+)$/.exec(String(input))?.[1]?.replace("/", ".");
  const answer = method && engine.get(method);
  if (!answer) throw new TypeError("offline");
  const { args } = JSON.parse(String(init?.body)) as { args: never[] };
  calls.push([method, ...args]);
  try {
    return Response.json({ result: await answer(...args) });
  } catch (refusal) {
    return Response.json(refusal, { status: 400 });
  }
}) as typeof fetch;
const refuse = (reason: string) => () => {
  throw { code: "invalid", message: "raw engine text", reason };
};

const { createRoot } = await import("react-dom/client");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { LocaleProvider } = await import("@/shared/providers");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { PROVIDERS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { noteEngineChat } = await import("@/features/local-engine/chats");
const { CliTurnParts } = await import("./CliTurnParts");
const { msg } = await import("@/shared/lib/messages");
const { PAIRED_ENV, pairedFetch } = await import("@/shared/lib/__fixtures__/paired-fetch");
const { AddSecretDialog } = await import("./AddSecretDialog");

after(() => dom.window.close());

const pushed: string[] = [];
const router = { push: (href: string) => void pushed.push(href), replace() {}, refresh() {}, prefetch() {}, back() {}, forward() {} };
const unmounts: Array<() => void> = [];
afterEach(async () => {
  await React.act(async () => unmounts.splice(0).forEach((unmount) => unmount()));
  engine.clear();
  calls = [];
  inbox = null;
  pushed.length = 0;
  env.localMode = true;
  ready = false;
  document.body.replaceChildren();
});

async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  unmounts.push(() => root.unmount());
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <AppRouterContext.Provider value={router as never}>{node}</AppRouterContext.Provider>
      </LocaleProvider>,
    ),
  );
  await settle();
  return container;
}
const settle = () => React.act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
const show = (...requests: AgentRequest[]) =>
  mount(<CliTurnParts message={{ role: "assistant", content: "", requests }} streaming />);

const button = (label: string) =>
  [...document.querySelectorAll("button")].find((each) => each.textContent?.trim() === label && !each.hidden);
async function press(label: string) {
  const found = button(label);
  assert.ok(found && !found.disabled, `"${label}" is ready`);
  await React.act(async () => found.click());
  await settle();
}
async function type(input: HTMLInputElement | null | undefined, value: string) {
  assert.ok(input, "the input shows");
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}
const inputs = () => [...document.querySelectorAll<HTMLInputElement>("input")];
const passwords = () => inputs().filter((each) => each.type === "password");
const text = () => document.body.textContent ?? "";

let next = 0;
const ask = (more: Partial<AgentRequest>): AgentRequest => ({
  id: `r${(next += 1)}`,
  chat_id: "c1",
  kind: "secret",
  status: "pending",
  answerable: true,
  ...more,
});

void test("a secret goes only to the engine, and the card then shows that it is saved", async () => {
  const request = ask({ label: "Weather API key", reason: "To read the forecast", url: "https://keys.example.test/new" });
  engine.set("requests.saveSecret", () => ({ ...request, status: "saved", answerable: false }));
  await show(request);
  assert.match(text(), /The agent asks for: Weather API key/);
  assert.match(text(), /To read the forecast/);
  assert.equal(document.querySelector("a")?.href, "https://keys.example.test/new");
  assert.equal(button("Save")?.disabled, true);
  await type(passwords()[0], " typed-value ");
  await press("Save");
  assert.deepEqual(calls, [["requests.saveSecret", "c1", request.id, { "": "typed-value" }]]);
  assert.match(text(), /Secret saved: Weather API key/);
  assert.equal(document.body.innerHTML.includes("typed-value"), false);
  assert.equal(inputs().length, 0);
  assert.equal(JSON.stringify({ ...localStorage }).includes("typed-value"), false);
});

void test("a request with fields sends each typed field, and an optional one can stay empty", async () => {
  const request = ask({
    label: "Mail account",
    fields: [
      { name: "user", label: "User" },
      { name: "password", label: "Password" },
      { name: "otp", label: "Code", optional: true },
    ],
  });
  engine.set("requests.saveSecret", () => ({ ...request, status: "saved", answerable: false }));
  await show(request);
  await type(passwords()[0], "me");
  assert.equal(button("Save")?.disabled, true);
  await type(passwords()[1], "pass");
  await press("Save");
  assert.deepEqual(calls[0]?.slice(3), [{ user: "me", password: "pass" }]);
});

void test("Skip declines, and a card that another window answered shows that answer", async () => {
  const first = ask({ label: "One" });
  engine.set("requests.declineSecret", () => ({ ...first, status: "declined", answerable: false }));
  await show(first);
  await press("Skip");
  assert.match(text(), /You skipped the secret: One/);

  const second = ask({ label: "Two" });
  engine.set("requests.saveSecret", refuse("not_pending"));
  engine.set("requests.read", () => ({ ...second, status: "cancelled", answerable: false }));
  await show(second);
  await type(passwords()[0], "typed-value");
  await press("Save");
  assert.match(text(), /The agent stopped waiting for the secret: Two/);
});

void test("a failed save keeps the typed value and says so in the user's language", async () => {
  const request = ask({ label: "Key" });
  engine.set("requests.saveSecret", refuse("unknown"));
  engine.set("requests.read", () => request);
  await show(request);
  await type(passwords()[0], "typed-value");
  await press("Save");
  assert.match(text(), /Couldn't save the secret\. Try again\./);
  assert.doesNotMatch(text(), /raw engine text/);
  assert.equal(passwords()[0]?.value, "typed-value");
});

void test("a chat that cannot answer, and the web, show a line and no field", async () => {
  await show(ask({ label: "Key", answerable: false }));
  assert.match(text(), /The agent waits for a secret: Key/);
  assert.equal(inputs().length, 0);
  env.localMode = false;
  document.body.replaceChildren();
  await show(ask({ label: "Key" }), ask({ kind: "link" }));
  assert.equal(inputs().length, 0);
});

const computer = (environmentId: string, name: string, status = "online") => ({ environmentId, name, status });

void test("a linked computer answers the link request", async () => {
  const request = ask({ kind: "link", label: "Studio", access: "full-access", environment_id: "e2" });
  engine.set("computerLinks.list", () => [computer("e1", "Laptop", "offline"), computer("e2", "Studio"), computer("e3", "Old", "expired")]);
  engine.set("requests.useLinked", () => ({ ...request, status: "linked", answerable: false, name: "Studio" }));
  await show(request);
  assert.deepEqual(
    inputs().filter((each) => each.type === "radio").map((each) => [each.value, each.checked]),
    [["e1", false], ["e2", true]],
  );
  await press("Link");
  assert.deepEqual(calls.at(-1), ["requests.useLinked", "c1", request.id, "e2"]);
  assert.match(text(), /Studio is linked\. Access: /);
});

void test("a code links a new computer, and a bad code says what to do", async () => {
  const request = ask({ kind: "link" });
  engine.set("computerLinks.list", () => []);
  engine.set("computerLinks.connect", refuse("not_a_code"));
  engine.set("requests.read", () => request);
  await show(request);
  assert.equal(button("Link")?.disabled, true);
  await type(passwords()[0], "bad");
  await press("Link");
  assert.match(text(), /The code is not valid or it expired/);
  assert.equal(calls.some(([method]) => method === "requests.useLinked"), false);

  engine.set("computerLinks.connect", () => ({ environmentId: "e9" }));
  engine.set("requests.useLinked", () => ({ ...request, status: "linked", answerable: false, name: "Tower" }));
  await type(passwords()[0], "good-code");
  await press("Link");
  assert.deepEqual(calls.slice(-2), [
    ["computerLinks.connect", "good-code"],
    ["requests.useLinked", "c1", request.id, "e9"],
  ]);
  assert.match(text(), /Tower is linked/);
});

void test("a code links no computer when the request is closed or does not load", async () => {
  const connects = () => calls.filter(([method]) => method === "computerLinks.connect");
  engine.set("computerLinks.list", () => []);
  engine.set("computerLinks.connect", () => ({ environmentId: "e9" }));
  engine.set("requests.useLinked", refuse("already_answered"));

  const unread = ask({ kind: "link" });
  engine.set("requests.read", refuse("unknown"));
  await show(unread);
  await type(passwords()[0], "good-code");
  await press("Link");
  assert.deepEqual(connects(), []);
  assert.equal(passwords()[0]?.value, "good-code");
  assert.ok(document.querySelector('[role="alert"]'), text());

  document.body.replaceChildren();
  const removed = ask({ kind: "link" });
  engine.set("requests.read", () => ({ ...removed, status: "cancelled", answerable: false }));
  await show(removed);
  await type(passwords()[0], "good-code");
  await press("Link");
  assert.deepEqual(connects(), []);
  assert.ok(text().includes(msg("agent.link_card.cancelled")), text());
  assert.equal(passwords().length, 0);
});

void test("the link card declines, and a failed list can load again", async () => {
  const request = ask({ kind: "link" });
  await show(request);
  engine.set("computerLinks.list", () => [computer("e1", "Laptop")]);
  await press("Try again");
  assert.match(text(), /Laptop/);
  engine.set("requests.declineLink", () => ({ ...request, status: "declined", answerable: false }));
  await press("Skip");
  assert.match(text(), /You did not link a computer/);
});

void test("a chat that the agent started shows its title and opens", async () => {
  await show(ask({ kind: "chat", status: "created", answerable: false, target_chat_id: "c7" }));
  assert.match(text(), /The agent started a new chat/);
  await React.act(async () => noteEngineChat({ id: "c7", title: "Fix the build", updatedAt: "2026-12-30T00:00:00Z" } as never));
  assert.match(text(), /The agent started a new chat: Fix the build/);
  await React.act(async () => document.querySelector("button")!.click());
  assert.equal(pushed.length, 1);
  assert.match(pushed[0]!, /c7/);
});

void test("the /secret window takes NAME=value, refuses a taken name, and forgets the value", async () => {
  const added: unknown[] = [];
  let open = true;
  await mount(
    <AddSecretDialog open onOpenChange={(value) => (open = value)} takenNames={["TAKEN"]} onAdd={(secret) => added.push(secret)} />,
  );
  const [value, name] = inputs();
  assert.equal(value?.type, "password");
  assert.equal(button("Add to the message")?.disabled, true);
  await type(value, "TAKEN=hush");
  assert.equal(name?.value, "TAKEN");
  assert.match(text(), /already has a secret with this name/);
  await type(name, "my key");
  assert.match(text(), /Use only English letters/);
  await type(name, "OTHER");
  await press("Add to the message");
  assert.deepEqual(added, [{ name: "OTHER", value: "hush", text: "hush" }]);
  assert.equal(open, false);
  assert.equal(value?.value, "");
});

const SOURCES = { sources: [{ id: "s1", name: "Work", account: "team.test", uses: [] }] };
const radio = (label: string) =>
  [...document.querySelectorAll<HTMLElement>("[role=radio]")].find((each) => each.textContent?.trim() === label);
async function pickSource(reference: string) {
  const option = radio(msg("secret_sources.from_source"));
  assert.ok(option, "the source can be chosen");
  await React.act(async () => option.click());
  await type(document.querySelector<HTMLInputElement>(`[aria-label="${msg("secret_sources.reference")}"]`), reference);
}

void test("a secret card can name a place in a secret source, and says when it cannot be read", async () => {
  ready = true;
  const request = ask({ label: "Key" });
  engine.set("secretSources.list", () => SOURCES);
  engine.set("requests.read", () => request);
  engine.set("requests.saveReference", refuse("reference_unreadable"));
  await show(request);
  await pickSource("op://vault/item");
  await press("Save");
  assert.match(text(), new RegExp(msg("secret_sources.unreadable")));
  assert.doesNotMatch(text(), /raw engine text/);
  engine.set("requests.saveReference", () => ({ ...request, status: "saved", answerable: false }));
  await press("Save");
  assert.deepEqual(calls.at(-1), ["requests.saveReference", "c1", request.id, { provider: "s1", reference: "op://vault/item" }]);
  assert.match(text(), /Secret saved: Key/);
});

void test("/secret adds a place only where the chat can read one, and stays open after a failure", async () => {
  ready = true;
  engine.set("secretSources.list", () => SOURCES);
  const props = { open: true, onOpenChange: () => {}, takenNames: [], onAdd: () => assert.fail("no value was typed") };
  await mount(<AddSecretDialog {...props} />);
  assert.equal(radio(msg("secret_sources.from_source")), undefined);
  await React.act(async () => unmounts.splice(0).forEach((unmount) => unmount()));
  const added: unknown[] = [];
  await mount(<AddSecretDialog {...props} onAddReference={async (...args) => added.push(args) > 1} />);
  await pickSource("op://vault/item");
  await type(inputs().find((each) => each.id.endsWith("-name")), "API_KEY");
  await press(msg("agent.composer.add"));
  assert.match(text(), new RegExp(msg("secret_sources.unreadable")));
  await press(msg("agent.composer.add"));
  assert.deepEqual(added, Array(2).fill(["API_KEY", { provider: "s1", reference: "op://vault/item" }]));
});

const report = {
  kind: "bug",
  subject: "The file tool lost a line",
  expected: "All lines stay",
  actual: "The last line went away",
  workaround: "",
  outline: { truncated: false, steps: [{ turn: 1, type: "tool", tool: "edit", outcome: "error", duration_ms: 12 }] },
  conversation: { truncated: true, steps: [{ turn: 1, type: "user", text: "words of the user" }] },
} as const satisfies AgentRequest["report"];

void test("a report goes to the Skynet team only on a click, without the messages, and shows its reference", async () => {
  setDevicePrefs({ localUsageData: "minimal" });
  const request = ask({ kind: "feedback", report });
  engine.set("requests.read", () => request);
  engine.set("managedPolicy.get", () => null);
  engine.set("requests.closeReport", () => ({ ...request, status: "cancelled", answerable: false }));
  const posts: Array<{ message: string; attachments: Array<{ content: string }> }> = [];
  inbox = (body) => {
    posts.push(body);
    return Response.json({ reference: "FB-9" }, { status: 201 });
  };
  await show(request);
  assert.match(text(), /Nothing left this computer yet/);
  assert.match(text(), /The last line went away/);
  // The user can read the messages before the choice to send them.
  assert.match(text(), /words of the user/);
  assert.deepEqual([posts.length, calls.length], [0, 0]);
  await press("Send report");
  assert.equal(posts.length, 1);
  assert.match(posts[0]!.message, /^Bug: The file tool lost a line\n\nExpected\nAll lines stay/);
  assert.deepEqual(posts[0]!.attachments.map(({ content }) => content), ["#1 tool edit error 12 ms"]);
  assert.deepEqual(calls.at(-1), ["requests.closeReport", "c1", request.id, "send"]);
  assert.match(text(), /Reference: FB-9/);
});

void test("a report that did not go out stays, and the messages go only after their own choice", async () => {
  setDevicePrefs({ localUsageData: "minimal" });
  const request = ask({ kind: "feedback", report });
  engine.set("requests.read", () => request);
  engine.set("managedPolicy.get", () => null);
  inbox = () => Response.json({ code: "hosted_link.not_linked" }, { status: 409 });
  await show(request);
  await press("Send report");
  assert.match(text(), /Sign in to your Skynet account/);
  assert.ok(!calls.some(([method]) => method === "requests.closeReport"));

  const contents: string[] = [];
  inbox = ({ attachments }) => {
    contents.push(...attachments.map(({ content }) => content));
    return Response.json({ reference: "FB-10" }, { status: 201 });
  };
  const box = document.querySelector<HTMLElement>('[aria-label="Steps of the chat, with messages"]');
  await React.act(async () => box!.click());
  await press("Send report");
  assert.match(contents.join("|"), /words of the user/);
  // The engine did not take the answer, but the report is out: no second send.
  assert.match(text(), /Reference: FB-10/);
  assert.equal(button("Send report"), undefined);
});

void test("each send of one report gives the server the same id, and another report gives another id", async () => {
  setDevicePrefs({ localUsageData: "minimal" });
  engine.set("managedPolicy.get", () => null);
  const ids: Array<string | null> = [];
  // The email can be out although no answer came, so the server must know a repeat.
  inbox = (_body, headers) => {
    ids.push(headers.get("Idempotency-Key"));
    return Response.json({ code: "accounts.email_delivery_unavailable" }, { status: 425 });
  };
  for (const clicks of [2, 1]) {
    const request = ask({ kind: "feedback", report });
    engine.set("requests.read", () => request);
    document.body.replaceChildren();
    await show(request);
    for (let click = 0; click < clicks; click++) await press("Send report");
  }
  assert.ok(ids[0]);
  assert.equal(ids[1], ids[0]);
  assert.notEqual(ids[2], ids[0]);
  assert.match(text(), /already sends this report/);
});

void test("a repeat with another choice of steps gives the server another id, so the new steps go out", async () => {
  setDevicePrefs({ localUsageData: "minimal" });
  const request = ask({ kind: "feedback", report });
  engine.set("requests.read", () => request);
  engine.set("managedPolicy.get", () => null);
  const ids: Array<string | null> = [];
  inbox = (_body, headers) => {
    ids.push(headers.get("Idempotency-Key"));
    return Response.json({ code: "accounts.email_delivery_unavailable" }, { status: 502 });
  };
  await show(request);
  await press("Send report");
  const box = document.querySelector<HTMLElement>('[aria-label="Steps of the chat, with messages"]');
  await React.act(async () => box!.click());
  await press("Send report");
  assert.equal(ids.length, 2);
  // The first report can be out although its answer got lost. The server would take the second one as a repeat.
  assert.notEqual(ids[1], ids[0]);
  await React.act(async () => box!.click());
  await press("Send report");
  assert.equal(ids[2], ids[0]);
});

void test("a sent report whose answer did not reach the agent says so, and Try again sends only the answer", async () => {
  setDevicePrefs({ localUsageData: "minimal" });
  const request = ask({ kind: "feedback", report });
  let sent = 0;
  inbox = () => {
    sent += 1;
    return Response.json({ reference: "FB-15" }, { status: 201 });
  };
  engine.set("requests.read", () => request);
  engine.set("managedPolicy.get", () => null);
  await show(request);
  await press("Send report");
  assert.match(text(), /Reference: FB-15/);
  assert.match(text(), /The agent still waits/);
  await press("Try again");
  assert.match(text(), /The agent still waits/);

  engine.set("requests.closeReport", () => ({ ...request, status: "cancelled", answerable: false }));
  await press("Try again");
  assert.match(text(), /Reference: FB-15/);
  assert.doesNotMatch(text(), /still waits/);
  assert.equal(button("Try again"), undefined);
  assert.equal(sent, 1);
});

void test("a sent report that the page finds after a reload also offers the answer again", async () => {
  const request = ask({ kind: "feedback", report });
  localStorage.setItem("skynet.sent-reports", JSON.stringify([[request.id, "FB-16"]]));
  await show(request);
  assert.match(text(), /The agent still waits/);
  engine.set("requests.closeReport", () => ({ ...request, status: "cancelled", answerable: false }));
  await press("Try again");
  assert.doesNotMatch(text(), /still waits/);
});

void test("a report that another window answered does not go out, and Skip sends nothing", async () => {
  setDevicePrefs({ localUsageData: "minimal" });
  const first = ask({ kind: "feedback", report });
  let sent = 0;
  inbox = () => {
    sent += 1;
    return Response.json({ reference: "FB-11" }, { status: 201 });
  };
  engine.set("managedPolicy.get", () => null);
  engine.set("requests.read", () => ({ ...first, status: "declined", answerable: false }));
  await show(first);
  await press("Send report");
  assert.match(text(), /You did not send the agent's report/);

  const second = ask({ kind: "feedback", report });
  engine.set("requests.closeReport", () => ({ ...second, status: "declined", answerable: false }));
  document.body.replaceChildren();
  await show(second);
  await press("Skip");
  assert.deepEqual(calls.at(-1), ["requests.closeReport", "c1", second.id, "decline"]);
  assert.equal(sent, 0);
});

void test("a report that went out before a reload does not go out again, and the agent gets its answer", async () => {
  const request = ask({ kind: "feedback", report });
  localStorage.setItem("skynet.sent-reports", JSON.stringify([[request.id, "FB-12"]]));
  engine.set("requests.closeReport", () => ({ ...request, status: "cancelled", answerable: false }));
  inbox = () => assert.fail("the report went out again");
  await show(request);
  assert.match(text(), /Reference: FB-12/);
  assert.equal(button("Send report"), undefined);
  assert.deepEqual(calls, [["requests.closeReport", "c1", request.id, "send"]]);
});

void test("a sent report keeps its reference for the next load, also when the engine does not take the answer", async () => {
  setDevicePrefs({ localUsageData: "minimal" });
  const request = ask({ kind: "feedback", report });
  engine.set("requests.read", () => request);
  engine.set("managedPolicy.get", () => null);
  inbox = () => Response.json({ reference: "FB-13" }, { status: 201 });
  await show(request);
  await press("Send report");
  const kept = JSON.parse(localStorage.getItem("skynet.sent-reports") ?? "[]") as Array<[string, string]>;
  assert.deepEqual(kept.at(-1), [request.id, "FB-13"]);
});

void test("an organization that turns off the usage data also stops a report, and Skip still works", async () => {
  setDevicePrefs({ localUsageData: "minimal" });
  const request = ask({ kind: "feedback", report });
  const off = { organization: "Acme", values: {}, lockedSettings: [], limits: { telemetry: false } };
  let sent = 0;
  inbox = () => {
    sent += 1;
    return Response.json({ reference: "FB-14" }, { status: 201 });
  };
  engine.set("requests.read", () => request);
  engine.set("requests.closeReport", () => ({ ...request, status: "declined", answerable: false }));
  // The page did not see the policy yet, so the click reads it.
  engine.set("managedPolicy.get", () => off);
  await show(request);
  await press("Send report");
  assert.match(text(), /Acme does not allow reports to the Skynet team/);

  // A policy that the page cannot read does not let a report out.
  engine.delete("managedPolicy.get");
  await press("Send report");
  assert.equal(sent, 0);

  engine.set("managedPolicy.get", () => off);
  ready = true;
  await React.act(async () => void window.dispatchEvent(new dom.window.Event(PROVIDERS_CHANGED_EVENT)));
  await settle();
  assert.equal(button("Send report")?.disabled, true);
  assert.match(text(), /Acme does not allow reports to the Skynet team/);
  await press("Skip");
  assert.deepEqual(calls.at(-1), ["requests.closeReport", "c1", request.id, "decline"]);
  assert.equal(sent, 0);
});

void test("a report stays on this computer while the user's usage data is Off, as in T3, and the card says so", async () => {
  setDevicePrefs({ localUsageData: "off" });
  const first = ask({ kind: "feedback", report });
  inbox = () => assert.fail("the report left the computer");
  engine.set("managedPolicy.get", () => null);
  engine.set("requests.read", () => first);
  ready = true;
  await show(first);
  await settle();
  assert.match(text(), /“Usage data from local chats” is Off/);
  assert.match(text(), /Settings, under “Privacy Policy”/);
  assert.doesNotMatch(text(), /to the Skynet team/);

  // The engine did not take the answer: the card stays, and it does not say that it is closed.
  await press("Send report");
  assert.ok(button("Send report"));

  const closed = { ...first, status: "cancelled", answerable: false } as const;
  engine.set("requests.closeReport", () => closed);
  await press("Send report");
  assert.deepEqual(calls.at(-1), ["requests.closeReport", "c1", first.id, "send"]);
  assert.match(text(), /The report was not sent/);
  assert.equal(button("Send report"), undefined);

  // The reason stays after a later change of the setting.
  setDevicePrefs({ localUsageData: "minimal" });
  await React.act(async () => unmounts.splice(0).forEach((unmount) => unmount()));
  await show(closed);
  assert.match(text(), /The report was not sent/);

  setDevicePrefs({ localUsageData: "off" });
  const second = ask({ kind: "feedback", report });
  engine.set("requests.closeReport", () => ({ ...second, status: "declined", answerable: false }));
  await show(second);
  await press("Skip");
  assert.deepEqual(calls.at(-1), ["requests.closeReport", "c1", second.id, "decline"]);
  assert.match(text(), /You did not send the agent's report/);
});

void test("in a paired browser each answer needs the permission of its own call", async () => {
  const before = { ...env };
  const offline = globalThis.fetch;
  const choices = { computers: [{ environmentId: "e2", projectId: "p", name: "Studio", block: null }], code: null };
  const backend = pairedFetch((call) => {
    if (call.endsWith("/computerLinks/list")) return { result: [computer("e2", "Studio")] };
    if (call.endsWith("/engine/status")) return { state: "ready", message: null };
    if (call.endsWith("/secretSources/list")) return { result: SOURCES };
    if (call.endsWith("/handoff/options")) return { result: choices };
    return { result: null };
  });
  const on = (label: string) => {
    const found = button(label);
    return Boolean(found && !found.matches(":disabled"));
  };
  globalThis.fetch = backend.fetch;
  try {
    for (const [scopes, kind, want] of [
      ["orchestration:operate", "secret", { Skip: true, Save: true, place: false }],
      ["orchestration:operate providers:manage", "secret", { Skip: true, Save: true, place: true }],
      ["", "secret", { Skip: false, Save: false, place: false }],
      ["access:write", "link", { Skip: true, Link: false, code: false }],
      ["orchestration:operate access:read", "link", { Skip: false, Link: false, code: false }],
      ["access:read access:write", "link", { Skip: true, Link: true, code: true }],
      ["orchestration:operate", "handoff", { "Not now": true, Move: false }],
      ["access:read", "handoff", { "Not now": false, Move: false, "Paste a code": false }],
      ["orchestration:operate access:read", "handoff", { "Not now": true, Move: true, "Paste a code": false }],
      ["orchestration:operate access:read access:write", "handoff", { "Not now": true, Move: true, "Paste a code": true }],
    ] as const) {
      Object.assign(env, PAIRED_ENV, { pairedScopes: `orchestration:read ${scopes}` });
      await show(ask({ kind, label: "Key", environment_id: "e2" }));
      const input = passwords()[0];
      if (kind === "secret" && input && !input.matches(":disabled")) await type(input, "typed-value");
      const code = input && !input.matches(":disabled");
      const got = Object.fromEntries(
        Object.keys(want).map((label) => [
          label,
          label === "code" ? Boolean(code) : label === "place" ? text().includes(msg("secret_sources.from_source")) : on(label),
        ]),
      );
      assert.deepEqual(got, want, `${kind} with ${scopes}`);
      assert.deepEqual(backend.refused, [], `${kind} with ${scopes}`);
      await React.act(async () => unmounts.splice(0).forEach((unmount) => unmount()));
      document.body.replaceChildren();
    }
  } finally {
    globalThis.fetch = offline;
    for (const key of Object.keys(env)) delete (env as Record<string, unknown>)[key];
    Object.assign(env, before);
  }
});
