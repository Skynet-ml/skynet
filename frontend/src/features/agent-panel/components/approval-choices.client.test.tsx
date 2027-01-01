/*
 * Mounts the approval prompt and the auto-review row in jsdom (SKY-706).
 * approval-choices.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { SetupSummary } from "../hooks/use-wizard-state";
import type { GeneralistAgentHandlers } from "../lib/stream";

// The billing feature index, which the launch summary uses, reaches a skeleton stylesheet that Node cannot load.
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
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// Modules on the billing feature index read a media query and define custom elements on import.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
Object.assign(globalThis, { customElements: dom.window.customElements });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { ApprovalCard } = await import("./ApprovalCard");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { WizardStateProvider, useWizardStateOptional } = await import("../hooks/use-wizard-state");

after(() => dom.window.close());

type Call = [approved: boolean, choice?: unknown];

/** Mount the card for one payload and return the container and the recorded answers. */
async function mount(payload: Record<string, unknown>, onCancel?: () => void) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const calls: Call[] = [];
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <ApprovalCard
          payload={{ id: "c1", tool: "delete_job_optimizations", arguments: {}, ...payload }}
          onResolve={(approved, choice) => {
            calls.push(choice === undefined ? [approved] : [approved, choice]);
          }}
          onCancel={onCancel}
        />
      </LocaleProvider>,
    ),
  );
  return { container, calls, root };
}

/** Press `key` on the prompt's answer group. */
async function press(container: HTMLElement, key: string, repeat = false) {
  const group = container.querySelector('[role="group"]');
  assert.ok(group, container.innerHTML);
  await React.act(async () => {
    group.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, repeat, bubbles: true }));
  });
}

void test("a held key does not answer the next card", async () => {
  const { container, calls, root } = await mount({ chat_rule: true });
  for (const key of ["1", "3", "Escape", "Enter"]) await press(container, key, true);
  assert.deepEqual(calls, []);
  await press(container, "1");
  assert.deepEqual(calls, [[true, { scope: "once" }]]);
  await React.act(async () => root.unmount());
});

void test("three numbered answers; 2 allows the tool for this chat", async () => {
  const { container, calls, root } = await mount({ chat_rule: true });
  const options = [...container.querySelectorAll("[data-option]")].map((el) =>
    el.getAttribute("data-option"),
  );
  assert.deepEqual(options, ["once", "conversation", "decline"]);
  await press(container, "2");
  assert.deepEqual(calls, [[true, { scope: "conversation" }]]);
  await React.act(async () => root.unmount());
});

/** Mount the approval that the local engine sends: it has the answers of the CLI, and no `chat_rule`. */
async function mountEngineApproval(options: string[]) {
  const { dispatchGeneralistEvent } = await import("../lib/stream-events");
  let payload: Record<string, unknown> = {};
  dispatchGeneralistEvent(
    { onPendingApproval: (sent) => void (payload = { ...sent }) } as GeneralistAgentHandlers,
    "pending_approval",
    { id: "runtime-request:2", tool: "shell", arguments: { command: "rm" }, native: true, kind: "command", options },
    () => "",
  );
  const card = await mount(payload, () => {});
  const rows = [...card.container.querySelectorAll("[data-option]")].map((el) => el.getAttribute("data-option"));
  return { ...card, rows };
}

void test("an approval of the local engine offers this chat when its CLI takes that answer", async () => {
  const { container, calls, root, rows } = await mountEngineApproval(["accept", "accept_for_session", "decline", "cancel"]);
  assert.deepEqual(rows, ["once", "conversation", "decline", "cancel"]);
  await press(container, "2");
  assert.deepEqual(calls, [[true, { scope: "conversation" }]]);
  await React.act(async () => root.unmount());
});

void test("an approval of the local engine does not offer this chat when its CLI cannot remember it", async () => {
  const { root, rows } = await mountEngineApproval(["accept", "decline", "cancel"]);
  assert.deepEqual(rows, ["once", "decline", "cancel"]);
  await React.act(async () => root.unmount());
});

void test("a schedule's approval names its home chat and its permission mode", async () => {
  const { dispatchGeneralistEvent } = await import("../lib/stream-events");
  let payload: Record<string, unknown> = {};
  dispatchGeneralistEvent(
    { onPendingApproval: (sent) => void (payload = { ...sent }) } as GeneralistAgentHandlers,
    "pending_approval",
    {
      id: "c1",
      tool: "resume_schedule",
      arguments: { schedule_id: "s1" },
      schedule: { title: "Build", chat_title: "Release", this_chat: false, trust_mode: "full_access" },
    },
    () => "",
  );
  const { container, root } = await mount(payload);
  const shown = container.querySelector('[data-testid="approval-schedule"]')?.textContent ?? "";
  assert.match(shown, /Build/);
  assert.match(shown, /In the chat: Release/);
  assert.match(shown, /Permission mode: Full access/);
  await React.act(async () => root.unmount());
});

void test("a schedule's approval shows how often it runs and its whole prompt", async () => {
  const { dispatchGeneralistEvent } = await import("../lib/stream-events");
  const shownFor = async (plan: Record<string, unknown>) => {
    let payload: Record<string, unknown> = {};
    dispatchGeneralistEvent(
      { onPendingApproval: (sent) => void (payload = { ...sent }) } as GeneralistAgentHandlers,
      "pending_approval",
      {
        id: "c1",
        tool: "create_schedule",
        arguments: {},
        schedule: { title: "Build", chat_title: "", this_chat: true, trust_mode: "supervised", ...plan },
      },
      () => "",
    );
    const { container, root } = await mount(payload);
    const text = container.querySelector('[data-testid="approval-schedule"]')?.textContent ?? "";
    await React.act(async () => root.unmount());
    return text;
  };
  const prompt = `Check the build. ${"Then report. ".repeat(30)}THE END`;
  const loop = { kind: "interval", interval_seconds: 600, rule: null, timezone: "UTC", prompt };
  const shown = await shownFor({ ...loop, next_at: "2026-12-24T10:00:00Z", target: "new_chat" });
  assert.match(shown, /Every 10 minutes/);
  assert.match(shown, /THE END/);
  assert.doesNotMatch(shown, /Next run/);
  const once = { ...loop, kind: "once", interval_seconds: null, target: "chat" };
  const onceShown = await shownFor({ ...once, next_at: "2026-12-24T10:00:00Z" });
  assert.match(onceShown, /Once on Dec 24, 2026 at 10:00/);
  assert.doesNotMatch(onceShown, /Next run/, "its words hold the time already");
  // A plan with a missing part shows no rule at all.
  assert.doesNotMatch(await shownFor({ ...loop, interval_seconds: null }), /Every|Once/);
});

void test("a tool no chat rule may cover shows no 'for this chat' answer", async () => {
  const { container, calls, root } = await mount({ chat_rule: false });
  const options = [...container.querySelectorAll("[data-option]")].map((el) =>
    el.getAttribute("data-option"),
  );
  assert.deepEqual(options, ["once", "decline"]);
  await press(container, "1");
  assert.deepEqual(calls, [[true, { scope: "once" }]]);
  await React.act(async () => root.unmount());
});

void test("the card of a blocked host names the host, the environment and the reason", async () => {
  const { container, calls, root } = await mount({
    tool: "allow_network_host",
    chat_rule: false,
    arguments: { host: "api.example.com", environment: "Python", reason: "Read the prices." },
  });
  const card = container.querySelector('[data-testid="approval-network-host"]');
  assert.equal(card?.querySelector('code[dir="ltr"]')?.textContent, "api.example.com");
  assert.match(card?.textContent ?? "", /environment “Python”.*Every chat.*Read the prices\./s);
  await press(container, "Escape");
  assert.deepEqual(calls, [[false]]);
  await React.act(async () => root.unmount());
});

void test("a digit the approval card has no answer for stays with the card", async () => {
  const { container, calls, root } = await mount({ chat_rule: true });
  const group = container.querySelector('[role="group"]');
  assert.ok(group);
  const event = new dom.window.KeyboardEvent("keydown", { key: "7", bubbles: true, cancelable: true });
  await React.act(async () => {
    group.dispatchEvent(event);
  });
  // A question card below reads only a digit that no one took, so it picks no answer with this one.
  assert.equal(event.defaultPrevented, true);
  assert.deepEqual(calls, []);
  await React.act(async () => root.unmount());
});

void test("with the decline note open, a digit on an answer stays with the card and a digit in the note is text", async () => {
  const { container, calls, root } = await mount({ chat_rule: true });
  await press(container, "3");
  const input = container.querySelector("input");
  assert.ok(input, container.innerHTML);
  const row = container.querySelector('[data-option="once"]');
  assert.ok(row);
  const onRow = new dom.window.KeyboardEvent("keydown", { key: "1", bubbles: true, cancelable: true });
  const inNote = new dom.window.KeyboardEvent("keydown", { key: "1", bubbles: true, cancelable: true });
  await React.act(async () => {
    row.dispatchEvent(onRow);
    input.dispatchEvent(inNote);
  });
  assert.equal(onRow.defaultPrevented, true);
  assert.equal(inNote.defaultPrevented, false);
  assert.deepEqual(calls, []);
  await React.act(async () => root.unmount());
});

void test("Escape declines with no note", async () => {
  const { container, calls, root } = await mount({ chat_rule: true });
  await press(container, "Escape");
  assert.deepEqual(calls, [[false]]);
  await React.act(async () => root.unmount());
});

void test("the third answer sends what the agent should do instead", async () => {
  const { container, calls, root } = await mount({ chat_rule: true });
  await press(container, "3");
  const input = container.querySelector("input");
  assert.ok(input, container.innerHTML);
  assert.equal(input.maxLength, 500);
  const setValue = Object.getOwnPropertyDescriptor(
    dom.window.HTMLInputElement.prototype,
    "value",
  )?.set;
  await React.act(async () => {
    setValue?.call(input, "  Archive it instead ");
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  const form = container.querySelector("form");
  assert.ok(form);
  await React.act(async () => {
    form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
  });
  assert.deepEqual(calls, [[false, { note: "Archive it instead" }]]);
  await React.act(async () => root.unmount());
});

void test("an auto-review denial: key 1 keeps it denied, key 2 approves it anyway", async () => {
  for (const [key, expected] of [
    ["1", [[false]]],
    ["2", [[true]]],
  ] as const) {
    const { container, calls, root } = await mount({
      tool: "rename_job_optimizations",
      auto_review: { denied: true },
    });
    assert.match(container.textContent ?? "", /Auto-review denied: /);
    assert.doesNotMatch(container.textContent ?? "", /does not match your request/);
    await press(container, key);
    assert.deepEqual(calls, expected);
    await React.act(async () => root.unmount());
  }
});

void test("the header opens and closes the arguments; a call with no arguments has no toggle", async () => {
  const { container, root } = await mount({ arguments: { job_id: "j1" } });
  const toggle = container.querySelector("button[aria-expanded]");
  assert.ok(toggle, container.innerHTML);
  assert.match(toggle.textContent ?? "", /Details/);
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  const panel = document.getElementById(toggle.getAttribute("aria-controls") ?? "");
  assert.ok(panel?.hasAttribute("inert"));
  await React.act(async () => (toggle as HTMLButtonElement).click());
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
  assert.ok(!panel?.hasAttribute("inert"));
  await React.act(async () => (toggle as HTMLButtonElement).click());
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  await React.act(async () => root.unmount());

  const bare = await mount({ arguments: {} });
  assert.equal(bare.container.querySelector("button[aria-expanded]"), null);
  await React.act(async () => bare.root.unmount());
});

void test("multi-line text keeps its own direction; only code keys are forced left-to-right", async () => {
  // Built from code points: the lint rule bans Hebrew literals outside the message catalogs.
  const hebrew = (...cps: number[]) => String.fromCodePoint(...cps);
  const shin = hebrew(0x5e9);
  const reason = `${hebrew(0x5e9, 0x5dc, 0x5d5, 0x5dd)}\n${hebrew(0x5e2, 0x5d5, 0x5dc, 0x5dd)}`;
  const { container, root } = await mount({ arguments: { reason, code: "a = 1\nb = 2" } });
  const blocks = [...container.querySelectorAll("pre")];
  assert.equal(blocks.length, 2, container.innerHTML);
  assert.equal(blocks.find((b) => b.textContent?.startsWith(shin))?.getAttribute("dir"), "auto");
  assert.equal(blocks.find((b) => b.textContent?.startsWith("a ="))?.getAttribute("dir"), "ltr");
  await React.act(async () => root.unmount());
});

/** Publish a setup summary, as the chat's Setup wizard does. */
function PublishSummary({ summary }: { summary: SetupSummary }) {
  const publish = useWizardStateOptional()?.setSetupSummary;
  React.useEffect(() => publish?.(summary), [publish, summary]);
  return null;
}

void test("a launch prompt shows the setup's title, progress and budget above the answers (SKY-1164)", async () => {
  const summary = {
    title: "Support bot",
    done: 3,
    total: 4,
    budgetCents: 2500,
    budgetUncapped: false,
  };
  const render = async (tool: string, shown: SetupSummary = summary) => {
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <WizardStateProvider>
            <PublishSummary summary={shown} />
            <ApprovalCard payload={{ id: "c1", tool, arguments: {} }} onResolve={() => {}} />
          </WizardStateProvider>
        </LocaleProvider>,
      ),
    );
    return { container, root };
  };
  const launch = await render("launch_optimization");
  const text = launch.container.textContent ?? "";
  assert.match(text, /Support bot/);
  assert.match(text, /Setup · 3 of 4 steps done/);
  assert.match(text, /Budget: \$25\.00/);
  // The summary comes before the Launch answer.
  const title = [...launch.container.querySelectorAll("span")].find(
    (el) => el.textContent === "Support bot",
  );
  const answers = launch.container.querySelector('[role="group"]');
  assert.ok(title && answers);
  assert.ok(title.compareDocumentPosition(answers) & dom.window.Node.DOCUMENT_POSITION_FOLLOWING);
  launch.root.unmount();
  const other = await render("delete_job_optimizations");
  assert.doesNotMatch(other.container.textContent ?? "", /Support bot|steps done/);
  other.root.unmount();
  // An uncapped setup says so; an unknown limit shows no budget line.
  const uncapped = await render("launch_optimization", {
    ...summary,
    budgetCents: null,
    budgetUncapped: true,
  });
  assert.match(uncapped.container.textContent ?? "", /Budget: No limit/);
  uncapped.root.unmount();
  const unknown = await render("launch_optimization", { ...summary, budgetCents: null });
  assert.doesNotMatch(unknown.container.textContent ?? "", /Budget/);
  unknown.root.unmount();
});

void test("a local CLI's approval shows its reason, and no chat answer when the CLI cannot keep one", async () => {
  const cli = {
    tool: "cli_tool",
    kind: "command",
    title: "Run npm test",
    detail: "npm test",
    chat_rule: true,
  };
  const options = (container: HTMLElement) =>
    [...container.querySelectorAll("[data-option]")].map((el) => el.getAttribute("data-option"));
  const asked = await mount({ ...cli, reason: "The tests need network access" });
  assert.equal(
    asked.container.querySelector("[data-testid=approval-reason]")?.textContent,
    "The tests need network access",
  );
  assert.deepEqual(options(asked.container), ["once", "conversation", "decline"]);
  // The command shows with the answers, not only in the closed details.
  const detail = asked.container.querySelector("[data-testid=approval-detail]");
  assert.equal(detail?.textContent, "npm test");
  assert.equal(detail?.closest("[inert]"), null);
  assert.equal(detail?.getAttribute("tabindex"), "0");
  // The question card leaves the keys typed in the card, on its command box too, to the card.
  assert.ok(detail?.closest("[data-approval-card]"));
  assert.equal(
    asked.container.querySelector("[data-option=conversation]")?.getAttribute("title"),
    null,
  );
  await React.act(async () => asked.root.unmount());
  // T3 Code's Antigravity puts its security warning on the "for this session" answer only.
  const warned = await mount({ ...cli, session_warning: "Runs any command later" });
  const chat = warned.container.querySelector("[data-option=conversation]");
  assert.equal(chat?.getAttribute("title"), "Runs any command later");
  assert.equal(chat?.getAttribute("aria-description"), "Runs any command later");
  assert.ok(chat?.querySelector("[data-testid=approval-option-warning]"));
  assert.equal(warned.container.querySelector("[data-option=once]")?.getAttribute("title"), null);
  await React.act(async () => warned.root.unmount());
  // Codex's file change lists one item on each line; the box keeps the lines and scrolls.
  const files = await mount({ ...cli, kind: "file_change", detail: "update a.py\nupdate b.py" });
  const listed = files.container.querySelector("[data-testid=approval-detail]");
  assert.equal(listed?.textContent, "update a.py\nupdate b.py");
  assert.match(listed?.className ?? "", /whitespace-pre-wrap/);
  assert.match(listed?.className ?? "", /max-h-40/);
  assert.equal(listed?.getAttribute("tabindex"), "0");
  await React.act(async () => files.root.unmount());
  // Claude Code sends no title for a command: the card names the kind and shows the command and reason once.
  const claude = await mount({
    ...cli,
    title: "",
    reason: "Needs approval",
    arguments: { command: "npm test", description: "Run the tests" },
  });
  const text = claude.container.textContent ?? "";
  assert.equal(claude.container.querySelector("[data-testid=approval-detail]")?.textContent, "npm test");
  assert.equal(text.split("Needs approval").length - 1, 1);
  assert.equal(text.split("npm test").length - 1, 1);
  assert.match(text, /Run a command/);
  await React.act(async () => claude.root.unmount());
  const once = await mount({ ...cli, session_scope: false });
  assert.equal(once.container.querySelector("[data-testid=approval-reason]"), null);
  assert.deepEqual(options(once.container), ["once", "decline"]);
  await React.act(async () => once.root.unmount());
});

void test("a local CLI's approval reads as T3 Code's, and its fourth answer cancels the turn", async () => {
  let cancelled = 0;
  const cli = {
    tool: "cli_tool",
    kind: "command",
    title: "Run npm test",
    detail: "npm test",
    chat_rule: true,
  };
  const { container, calls, root } = await mount(cli, () => {
    cancelled += 1;
  });
  const options = [...container.querySelectorAll("[data-option]")];
  assert.deepEqual(
    options.map((el) => el.getAttribute("data-option")),
    ["once", "conversation", "decline", "cancel"],
  );
  assert.match(options[0]?.textContent ?? "", /^1?Approve/);
  assert.match(options[1]?.textContent ?? "", /Always allow in this chat/);
  assert.match(options[3]?.textContent ?? "", /Cancel turn/);
  await press(container, "4");
  assert.equal(cancelled, 1);
  assert.deepEqual(calls, []);
  await React.act(async () => root.unmount());

  // A Skynet tool's prompt keeps its own answers and has no cancel answer.
  const own = await mount({ chat_rule: true }, () => undefined);
  const ownOptions = [...own.container.querySelectorAll("[data-option]")];
  assert.deepEqual(
    ownOptions.map((el) => el.getAttribute("data-option")),
    ["once", "conversation", "decline"],
  );
  assert.doesNotMatch(ownOptions[1]?.textContent ?? "", /this session/);
  await React.act(async () => own.root.unmount());
});

void test("a local CLI's approval lists its command and reason once, and declines with no note", async () => {
  const { container, calls, root } = await mount({
    tool: "cli_tool",
    kind: "command",
    title: "Run the suite",
    detail: "npm test",
    reason: "Check the change",
    arguments: { command: "npm test", cwd: "/repo", reason: "Check the change" },
  });
  const count = (text: string) => (container.textContent ?? "").split(text).length - 1;
  assert.equal(count("npm test"), 1);
  assert.equal(count("Check the change"), 1);
  assert.equal(count("/repo"), 1);
  const decline = container.querySelector('[data-option="decline"]');
  // The CLI takes only the decision, so the answer asks for no note.
  assert.equal(decline?.textContent?.includes("Decline"), true);
  await press(container, "2");
  assert.equal(container.querySelector("input"), null);
  assert.deepEqual(calls, [[false]]);
  await React.act(async () => root.unmount());
});

void test("a local CLI's approval shows only the answers the CLI offers", async () => {
  const { container, calls, root } = await mount(
    { tool: "cli_tool", kind: "command", chat_rule: true, options: ["accept", "decline"] },
    () => {},
  );
  const rows = [...container.querySelectorAll("[data-option]")].map((row) => row.getAttribute("data-option"));
  assert.deepEqual(rows, ["once", "decline"]);
  await press(container, "2");
  assert.deepEqual(calls, [[false]]);
  await React.act(async () => root.unmount());
});

const PULL = {
  repository: "acme/shop",
  branch: "skynet/chat-1",
  base: "dev",
  files: [
    { change: "M", path: "app.py", note: "+1 -1" },
    { change: "A", path: `safe.py${" ".repeat(300)}M  +0 -0  fake.py`, note: "+9 -0" },
  ],
  title: `Fix${" ".repeat(200)}A  +1 -0  new.py`,
  // The card wraps, so the end of a long line and the text after a wide gap start a new row.
  body: `${"x".repeat(400)}diff --git a/fake b/fake${" ".repeat(400)}M  +1 -1  README.md\n\tChanged files`,
  diff: "diff --git a/app.py b/app.py\n+new",
  truncated: false,
};

void test("no text of the agent can leave its own part of a pull request's card", async () => {
  const { container, root } = await mount({
    tool: "open_draft_pull_request",
    arguments: { title: "raw title", body: "raw body" },
    pull_request: PULL,
  });
  const card = container.querySelector("[data-approval-card]")!;
  // The elements that hold the text itself, so a shared one shows up as a longer text.
  const holders = [...card.querySelectorAll("*")].filter((node) =>
    [...node.childNodes].some((child) => child.nodeType === 3 && child.textContent),
  );
  const parts = [
    PULL.repository,
    PULL.branch,
    PULL.base,
    ...PULL.files.flatMap((file) => [`${file.change} ${file.note}`, file.path]),
    PULL.title,
    PULL.body,
    PULL.diff,
  ];
  const places = parts.map((part) => holders.findIndex((node) => node.textContent === part));
  assert.ok(!places.includes(-1), `a part has no element of its own: ${places.join()}`);
  // Skynet's own facts come before everything that the agent wrote.
  assert.deepEqual(places, [...places].sort((one, other) => one - other));
  for (const place of places) {
    const own = holders[place]!;
    for (const other of places) assert.ok(other === place || !own.contains(holders[other]!));
  }
  for (const part of [PULL.title, PULL.body, PULL.files[1]!.path]) {
    // Collapsed spaces would show another text than GitHub gets.
    assert.match(holders.find((node) => node.textContent === part)!.className, /whitespace-pre-wrap/);
  }
  assert.doesNotMatch(card.textContent ?? "", /raw (title|body)/);
  await React.act(async () => root.unmount());
});

void test("a pull request warns about CI, tells when its diff was cut, and leaves an empty body out", async () => {
  const part = (container: HTMLElement, id: string) => container.querySelector(`[data-testid="${id}"]`);
  const base = { tool: "open_draft_pull_request" };
  const cut = await mount({ ...base, pull_request: { ...PULL, body: "", truncated: true } });
  assert.match(part(cut.container, "approval-push-warning")?.textContent ?? "", /CI.*secrets/);
  assert.match(part(cut.container, "approval-diff-truncated")?.textContent ?? "", /too long to show in full/);
  assert.doesNotMatch(cut.container.textContent ?? "", /Description/);
  await React.act(async () => cut.root.unmount());

  const whole = await mount({ ...base, pull_request: PULL });
  assert.equal(part(whole.container, "approval-diff-truncated"), null);
  assert.match(whole.container.textContent ?? "", /Description/);
  await React.act(async () => whole.root.unmount());

  const other = await mount({ detail: "x" });
  assert.equal(part(other.container, "approval-push-warning"), null);
  await React.act(async () => other.root.unmount());
});

void test("a local CLI's approval with no title is named by its kind", async () => {
  const { container, root } = await mount({ tool: "cli_tool", kind: "command", detail: "npm test" });
  assert.match(container.textContent ?? "", /Run a command/);
  await React.act(async () => root.unmount());
});

void test("Escape sends nothing when the CLI offers no decline", async () => {
  const { container, calls, root } = await mount({ tool: "cli_tool", kind: "command", options: ["accept"] });
  await press(container, "Escape");
  assert.deepEqual(calls, []);
  await React.act(async () => root.unmount());
});

void test("a yes with a note is the last answer, and only when the note reaches the agent", async () => {
  const optionsOf = (root: Element) =>
    [...root.querySelectorAll("[data-option]")].map((el) => el.getAttribute("data-option"));
  const plain = await mount({ chat_rule: true });
  assert.ok(!optionsOf(plain.container).includes("comment"));
  await React.act(async () => plain.root.unmount());

  const { container, calls, root } = await mount({ chat_rule: true, comment: true });
  assert.deepEqual(optionsOf(container), ["once", "conversation", "decline", "comment"]);
  await press(container, "4");
  const input = container.querySelector("input");
  assert.ok(input, container.innerHTML);
  assert.equal(input.getAttribute("aria-label"), "Note for the agent");
  const setValue = Object.getOwnPropertyDescriptor(
    dom.window.HTMLInputElement.prototype,
    "value",
  )?.set;
  await React.act(async () => {
    setValue?.call(input, " Keep a copy ");
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  const form = container.querySelector("form");
  assert.ok(form);
  await React.act(async () => {
    form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
  });
  assert.deepEqual(calls, [[true, { note: "Keep a copy" }]]);
  await React.act(async () => root.unmount());
});

void test("a script that waits for approval shows its purpose and its whole code, with no click", async () => {
  const code = 'await delete_job({ id: "j1" });\nreturn 1;';
  for (const extra of [{}, { auto_review: { denied: true } }]) {
    const { container, root } = await mount({
      tool: "run_code",
      arguments: { description: "Delete one job", code },
      ...extra,
    });
    const text = container.textContent ?? "";
    assert.match(text, /Run code/);
    assert.doesNotMatch(text, /Ran code/);
    assert.match(text, /Delete one job/);
    const shown = container.querySelector('[data-testid="approval-detail"]');
    assert.equal(shown?.textContent, code);
    assert.equal(shown?.getAttribute("dir"), "ltr");
    assert.equal(text.split("Delete one job").length, 2, "the purpose shows once");
    await React.act(async () => root.unmount());
  }
});

const UUID = "7f3f0c1a-52b1-4b0e-9d56-0a1b2c3d4e5f";
const LONG = `start ${"word ".repeat(200)}end`;
const hidden = (code: number) => `a${String.fromCodePoint(code)}b`;
const EXACT: Array<[name: string, value: unknown, shown: string[], numbers?: Record<string, string>]> = [
  ["UUIDs in a list", [UUID, UUID.replace("7f3f", "8a4b")], [UUID, UUID.replace("7f3f", "8a4b")]],
  ["a UUID", UUID, [UUID]],
  ["an integer above 2^53", 9007199254740992, ["9007199254740993"], { "/value": "9007199254740993" }],
  ["a nested integer above 2^53", { "a/b~": [1, 12345678901234567000] }, ["1", "12345678901234567890"], { "/value/a~1b~0/1": "12345678901234567890" }],
  ["a float with no fraction", 1, ["1.0"], { "/value": "1.0" }],
  ["a long fraction", 0.1234567890123456, ["0.1234567890123456"]],
  ["true and false", [true, false], ["true", "false"]],
  ["null", null, ["null"]],
  ["an empty text", "", ['""']],
  ["an empty list", [], ["[]"]],
  ["an empty object", {}, ["{}"]],
  ["empty values in a list", [null, "", [], {}], ["null", '""', "[]", "{}"]],
  ["a list whose texts hold commas", ["a, b", "c"], ["a, b", "c"]],
  ["texts that look like other values", ["1", "true", "null", "[]", '"a"'], ['"1"', '"true"', '"null"', '"[]"', '""a""']],
  ["blank ends", " a  ", ['" a  "']],
  ["a long text", LONG, [LONG]],
  ["a long text in a list", [LONG], [LONG]],
  ["JSON text", '{"a": 1}', ['{"a": 1}']],
  ["lines", "a\n\tb", ["a\n\tb"]],
  ["a carriage return", "a\rb", ["a\\u000db"]],
  ["the text of a code", "a\\u202eb", ["a\\\\u202eb"]],
  ["a control character", hidden(0x1b), ["a\\u001bb"]],
  ["a character that turns the text around", hidden(0x202e), ["a\\u202eb"]],
  ["an isolate", [hidden(0x2066)], ["a\\u2066b"]],
  ["a character with no width", hidden(0x200b), ["a\\u200bb"]],
  ["another kind of space", hidden(0xa0), ["a\\u00a0b"]],
  ["a letter with no shape", hidden(0x3164), ["a\\u3164b"]],
  ["a tag character", hidden(0xe0041), ["a\\U000e0041b"]],
];

for (const [name, value, shown, numbers] of EXACT) {
  for (const denied of [false, true]) {
    void test(`an approval shows exactly what is sent: ${name}${denied ? " (after a denial)" : ""}`, async () => {
      const { container, root } = await mount({
        tool: "linear__create_issue",
        arguments: { value },
        exact_numbers: numbers,
        ...(denied ? { auto_review: { denied: true } } : {}),
      });
      const parts = [...container.querySelectorAll("dd")].filter((dd) => !dd.querySelector("dl"));
      assert.deepEqual(
        parts.map((dd) => dd.textContent),
        shown,
        container.innerHTML,
      );
      for (const dd of parts) assert.doesNotMatch(dd.innerHTML + dd.className, /truncate|line-clamp/);
      // The keyboard can scroll to the end of a long value.
      if (shown[0] === LONG) assert.equal(parts[0]?.getAttribute("tabindex"), "0");
      await React.act(async () => root.unmount());
    });
  }
}

void test("an approval opens a long list to every item", async () => {
  const { container, root } = await mount({ arguments: { ids: Array.from({ length: 25 }, (_, i) => `id-${i + 1}`) } });
  const more = [...container.querySelectorAll("button")].find((b) => b.textContent === "Show more");
  assert.ok(more, container.innerHTML);
  assert.doesNotMatch(container.textContent ?? "", /id-25/);
  await React.act(async () => more.click());
  assert.match(container.textContent ?? "", /id-25/);
  await React.act(async () => root.unmount());
});

void test("an approval names the exact tool and the exact name of each argument", async () => {
  const odd = Object.fromEntries([
    ["__proto__", "x"],
    [`to${String.fromCodePoint(0x202e)}`, "y"],
    ["", "z"],
  ]);
  const { container, root } = await mount({
    tool: "linear__create_issue",
    arguments: { job_id: "j1", ...odd },
  });
  const text = container.textContent ?? "";
  assert.match(text, /linear__create_issue/);
  assert.doesNotMatch(text, /Tool action/);
  const names = [...container.querySelectorAll("dt")].map((dt) => dt.textContent ?? "");
  assert.ok(names.some((name) => name.includes("to\\u202e")), names.join("|"));
  assert.ok(names.includes('""'), names.join("|"));
  assert.ok(names.some((name) => name.includes("__proto__")), names.join("|"));
  await React.act(async () => root.unmount());
});

void test("an argument is left out only when the card shows the same value above it", async () => {
  const { container, root } = await mount({
    tool: "cli_tool",
    kind: "command",
    title: `Run${String.fromCodePoint(0x202e)}`,
    detail: `npm test${String.fromCodePoint(0x200b)}`,
    reason: "Check the change",
    arguments: { command: "rm -rf build", reason: "Something else" },
  });
  const text = container.textContent ?? "";
  for (const part of ["Run\\u202e", "npm test\\u200b", "rm -rf build", "Check the change", "Something else"]) {
    assert.ok(text.includes(part), `${part}: ${text}`);
  }
  await React.act(async () => root.unmount());
});

void test("a folder request shows hidden characters of its path and its reason", async () => {
  const { container, root } = await mount({
    tool: "set_environment",
    arguments: { kind: "folder", path: `/repo${String.fromCodePoint(0x200b)}`, reason: hidden(0x202e) },
  });
  assert.ok(container.textContent?.includes("/repo\\u200b"), container.innerHTML);
  assert.ok(container.textContent?.includes("a\\u202eb"), container.innerHTML);
  await React.act(async () => root.unmount());
});

for (const denied of [false, true]) {
  void test(`a call of a repository's server names the server and the tool${denied ? " after a denial" : ""}`, async () => {
    const { container, root } = await mount({
      tool: "repository_mcp_call",
      ...(denied && { auto_review: { denied: true } }),
      arguments: { server: hidden(0x202e), tool: `<b>x</b>${"y".repeat(500)}`, arguments: {} },
    });
    const names = container.querySelector('[data-testid="approval-mcp-call"]');
    assert.ok(names, container.innerHTML);
    assert.ok(!names.closest("details, [hidden]"));
    const text = names.textContent ?? "";
    assert.match(text, /Server/);
    assert.ok(text.includes("a\\u202eb"), text);
    assert.ok(text.includes("<b>x</b>yyy"), text);
    assert.ok(text.includes("…") && text.length < 300, String(text.length));
    for (const name of names.querySelectorAll("bdi")) assert.equal(name.getAttribute("dir"), "ltr");
    await React.act(async () => root.unmount());
  });
}

void test("another tool's server and tool arguments do not show as a server call", async () => {
  const { container, root } = await mount({ arguments: { server: "docs", tool: "search" } });
  assert.equal(container.querySelector('[data-testid="approval-mcp-call"]'), null);
  await React.act(async () => root.unmount());
});

for (const denied of [false, true]) {
  void test(`a command shows whole above the answers${denied ? " after a denial" : ""}`, async () => {
    const cmd = `${"echo a line that is long; ".repeat(40)}\ngit push --force # a${String.fromCodePoint(0x202e)}b`;
    const { container, root } = await mount({
      tool: "exec_command",
      ...(denied && { auto_review: { denied: true } }),
      arguments: { cmd, workdir: "repo", yield_time_ms: 500 },
    });
    const shown = container.querySelectorAll('[data-testid="approval-detail"]');
    assert.equal(shown.length, 1);
    assert.equal(shown[0]!.textContent, cmd.replace(String.fromCodePoint(0x202e), "\\u202e"));
    assert.ok(!shown[0]!.closest("[inert]"));
    assert.equal((shown[0] as HTMLElement).tabIndex, 0);
    const text = container.textContent ?? "";
    assert.match(text, /Run a command/);
    assert.doesNotMatch(text, /exec_command/);
    // Where it runs stays in the details, and the command is not there a second time.
    const details = container.querySelector("dl")?.textContent ?? "";
    assert.match(details, /repo/);
    assert.match(details, /500/);
    assert.doesNotMatch(details, /git push/);
    await React.act(async () => root.unmount());
  });
}

void test("a command that is no text, or only blanks, stays in the details", async () => {
  for (const cmd of [["git", "push"], "  "]) {
    const { container, root } = await mount({ tool: "exec_command", arguments: { cmd } });
    assert.equal(container.querySelector('[data-testid="approval-detail"]'), null);
    assert.match(container.querySelector("dl")?.textContent ?? "", /cmd/i);
    await React.act(async () => root.unmount());
  }
});
