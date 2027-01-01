import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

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
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

// The select scrolls to its picked option; jsdom has no layout.
dom.window.Element.prototype.scrollIntoView = () => undefined;

const calls: Array<{ call: string; args: unknown[] }> = [];
let state = "on";
/** The answers of the engine's methods; a method without an answer fails. */
let engine: Record<string, (...args: never[]) => unknown> = {};
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname.replace(/^\/local\/engine\/(v1\/)?/, "");
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  if (path === "status") return json({ state });
  const { args } = JSON.parse(String(init!.body)) as { args: never[] };
  calls.push({ call: path, args });
  const answer = engine[path];
  return answer ? json({ result: answer(...args) }) : json({ code: "failed", message: "no" }, 502);
}) as typeof fetch;
const changes = () => calls.filter(({ args }) => args.length > 0 && typeof args[0] === "object");
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { BackgroundActivityRows } = await import("./BackgroundActivityRows");
const { EngineCleanupRows } = await import("./EngineCleanupRows");
const { SidebarLinkRows } = await import("./SidebarLinkRows");
const { AgentReportsRow } = await import("./AgentReportsRow");
const { AnswerStreamingRow } = await import("./AnswerStreamingRow");
const { ContinueChatsRow } = await import("./ContinueChatsRow");
const { LocalEngineRow } = await import("./LocalEngineRow");
const { DatabaseRow } = await import("./DatabaseRow");
const { DiffDefaultRows } = await import("./DiffDefaultRows");
const { DEFAULT_DEVICE_PREFS, parseDevicePrefs, setDevicePrefs } = await import(
  "@/shared/lib/device-prefs"
);
const { EngineWorktreeRows, LayoutCommandRows } = await import("./EngineWorktreeRows");
after(() => dom.window.close());

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 15)));
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].findLast(
    (node) => (node.getAttribute("aria-label") ?? node.textContent) === label,
  );
const click = async (label: string) => {
  const found = button(label);
  assert.ok(found, `a button "${label}"`);
  await React.act(async () => found.click());
  await settle();
};

// The sizes carry invisible direction marks.
const text = () => document.body.textContent!.replace(/[\u2066-\u2069]/g, "");
type Key = Parameters<typeof msg>[0];

/** Mount a node with a new engine answer book, run `body`, and unmount it. */
async function mounted(node: React.ReactNode, body: () => Promise<void>) {
  calls.length = 0;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(<LocaleProvider initialLocale="en">{node}</LocaleProvider>),
    );
    await settle();
    await body();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}
/** Pick an option of the select with this title. */
async function pick(title: Key, option: string) {
  const row = [...document.querySelectorAll<HTMLElement>('[role="combobox"]')].find(
    (node) =>
      (node.getAttribute("aria-label") ??
        document.getElementById(node.getAttribute("aria-labelledby") ?? "")?.textContent) === msg(title),
  );
  assert.ok(row, `a select "${title}"`);
  await React.act(async () => {
    row.focus();
    row.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
  });
  await settle();
  const found = [...document.querySelectorAll<HTMLElement>('[role="option"]')].find(
    (node) => node.textContent === option,
  );
  assert.ok(found, `an option "${option}"`);
  await React.act(async () => {
    found.focus();
    found.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  await settle();
}

const skynet = {
  worktrees_directory: "/trees",
  start_from_origin: true,
} as React.ComponentProps<typeof EngineWorktreeRows>["settings"];
const WORKTREES = { directory: "", startFromRemote: false, submodules: null };

void test("no row shows while the engine is off", async () => {
  state = "off";
  try {
    await mounted(
      <>
        <BackgroundActivityRows />
        <EngineCleanupRows />
        <EngineWorktreeRows settings={skynet} />
        <LayoutCommandRows folder="/repo" />
      </>,
      async () => {
        assert.equal(text(), "");
        assert.deepEqual(calls, []);
      },
    );
  } finally {
    state = "on";
  }
});

void test("the engine gets Skynet's folder and start point once, and the picked submodules", async () => {
  let held: object = WORKTREES;
  engine = {
    "worktrees/settings": () => held,
    "worktrees/changeSettings": (patch: object) => (held = { ...held, ...patch }),
  };
  await mounted(<EngineWorktreeRows settings={skynet} />, async () => {
    assert.deepEqual(changes(), [
      { call: "worktrees/changeSettings", args: [{ directory: "/trees", startFromRemote: true }] },
    ]);
    await pick("settings.worktrees.submodules", msg("settings.worktrees.submodules.none"));
    assert.deepEqual(changes()[1]?.args, [{ submodules: "none" }]);
    assert.deepEqual(held, { directory: "/trees", startFromRemote: true, submodules: "none" });
  });
});

void test("a folder that the engine refuses goes out only once", () => {
  engine = { "worktrees/settings": () => WORKTREES };
  return mounted(<EngineWorktreeRows settings={skynet} />, async () => {
    await settle();
    assert.equal(changes().length, 1);
  });
});

void test("a project command shows its text, and the approval names exactly that text", () => {
  let approved = false;
  const commands = () => [{ kind: "create", command: "./make-tree.sh", approved }];
  engine = {
    "worktrees/layoutCommands": commands,
    "worktrees/approveLayoutCommand": ({ command }: { command: string | null }) => {
      approved = command !== null;
      return commands();
    },
  };
  return mounted(<LayoutCommandRows folder="/repo" />, async () => {
    assert.match(text(), /\.\/make-tree\.sh/);
    await click(msg("settings.worktrees.layout.approve"));
    await click(msg("settings.worktrees.layout.revoke"));
    assert.deepEqual(
      changes().map(({ args }) => args[0]),
      ["./make-tree.sh", null].map((command) => ({ folder: "/repo", kind: "create", command })),
    );
  });
});

void test("a policy without project commands says so: no approval, but an old one can go", () => {
  const commands = (kept: boolean) => [
    { kind: "create", command: "./make-tree.sh", approved: false },
    { kind: "remove", command: "./drop-tree.sh", approved: kept },
  ];
  // The policy is read only from an engine that finished its start.
  state = "ready";
  engine = {
    "managedPolicy/get": () => ({
      organization: "Acme",
      supportUrl: null,
      values: {},
      limits: { worktreeLayoutCommands: false },
      lockedSettings: [],
    }),
    "worktrees/layoutCommands": () => commands(true),
    "worktrees/approveLayoutCommand": () => commands(false),
  };
  return mounted(<LayoutCommandRows folder="/repo" />, async () => {
    assert.ok(text().includes(msg("managed_policy.worktree_commands", { organization: "Acme" })));
    assert.ok(!text().includes(msg("settings.worktrees.layout.description")));
    assert.ok(!text().includes(msg("settings.worktrees.layout.approved")));
    assert.ok(!text().includes(msg("settings.worktrees.layout.not_approved")));
    assert.equal(button(msg("settings.worktrees.layout.approve"))!.disabled, true);
    await click(msg("settings.worktrees.layout.revoke"));
    assert.deepEqual(
      changes().map(({ args }) => args[0]),
      [{ folder: "/repo", kind: "remove", command: null }],
    );
  }).finally(() => {
    state = "on";
  });
});

void test("a failed read shows Try again, and that reads once more", () => {
  engine = {};
  return mounted(<BackgroundActivityRows />, async () => {
    engine = { "keepAwake/activity": () => ACTIVITY };
    await click(msg("settings.retry"));
    assert.ok(text().includes(msg("settings.activity.level")));
    assert.equal(button(msg("settings.retry")), undefined);
  });
});

const ACTIVITY = {
  level: "balanced",
  policy: "balanced",
  gitFetchSeconds: 30,
  accountCheckSeconds: 300,
  powerCheckSeconds: 30,
  idlePowerCheckSeconds: 120,
  pauseWhenLocked: true,
  pauseOnLowPower: true,
  pauseOnClientLowPower: true,
  pauseOnBattery: false,
};

void test("a preset sends its name, and an own level sends every interval", () => {
  let held = ACTIVITY;
  engine = {
    "keepAwake/activity": () => held,
    "keepAwake/setActivity": (next: Partial<typeof ACTIVITY>) => (held = { ...held, ...next }),
  };
  return mounted(<BackgroundActivityRows />, async () => {
    assert.ok(!text().includes(msg("settings.activity.git")));
    await pick("settings.activity.level", msg("settings.activity.battery"));
    await pick("settings.activity.level", msg("settings.activity.custom"));
    await pick("settings.activity.git", msg("settings.activity.off"));
    assert.deepEqual(
      changes().map(({ args }) => args[0]),
      [
        { level: "battery-saver" },
        { ...ACTIVITY, level: "custom" },
        { ...ACTIVITY, level: "custom", gitFetchSeconds: 0 },
      ],
    );
    assert.match(text(), /5 minutes/);
    const behindAndPauses = [...document.querySelectorAll<HTMLElement>('[role="switch"]')];
    assert.equal(behindAndPauses.length, 5);
    for (const control of [behindAndPauses[0]!, behindAndPauses[3]!, behindAndPauses[4]!]) {
      await React.act(async () => control.click());
      await settle();
    }
    const last = changes().at(-1)!.args[0] as typeof ACTIVITY;
    assert.deepEqual(
      [
        last.policy,
        last.pauseWhenLocked,
        last.pauseOnLowPower,
        last.pauseOnClientLowPower,
        last.pauseOnBattery,
      ],
      ["performance", true, true, false, true],
    );
  });
});

const RULES = {
  keepWhen: "any-local-files",
  worktreeAfterDays: null,
  worktreeSettledAfterDays: null,
  worktreeOnMerge: false,
  worktreeOnDelete: false,
  worktreeUnchanged: false,
  browserFilesAfterDays: null,
  logsAfterDays: null,
  oldToolCalls: false,
};
const REPORT = {
  automatic: false,
  finishedAt: "2026-12-01T10:00:00.000Z",
  bytesFreed: 2048,
  removed: 1,
  kept: 1,
  failed: 0,
  entries: [
    { kind: "worktree", outcome: "removed", path: "/trees/one", chatTitle: null, bytes: 2048 },
    { kind: "worktree", outcome: "kept", path: "/trees/two", chatTitle: "Second", bytes: null },
  ],
};
const cleanupSwitch = (title: Key) =>
  [...document.querySelectorAll<HTMLElement>('[role="switch"]')].find(
    (node) =>
      document.getElementById(node.getAttribute("aria-labelledby")!)?.textContent === msg(title),
  )!;

void test("every cleanup rule is off, and a rule turns on only after the confirmation", () => {
  let held: object = RULES;
  engine = {
    "storage/cleanup": () => held,
    "storage/lastCleanup": () => null,
    "storage/changeCleanup": (patch: object) => (held = { ...held, ...patch }),
    "storage/runCleanup": () => REPORT,
  };
  return mounted(<EngineCleanupRows />, async () => {
    const run = () => button(msg("settings.cleanup.run.button"))!;
    const toggle = async () => {
      await React.act(async () => cleanupSwitch("settings.cleanup.on_merge").click());
      await settle();
    };
    assert.equal(document.querySelectorAll('[role="switch"][aria-checked="true"]').length, 0);
    assert.equal(run().disabled, true);
    assert.ok(text().includes(msg("settings.cleanup.never")));

    await toggle();
    await click(msg("project_actions.cancel"));
    assert.deepEqual(changes(), []);
    await toggle();
    await click(msg("settings.cleanup.rule.confirm"));
    assert.deepEqual(changes(), [
      { call: "storage/changeCleanup", args: [{ worktreeOnMerge: true }] },
    ]);

    await click(msg("settings.cleanup.run.button"));
    assert.ok(!calls.some(({ call }) => call === "storage/runCleanup"));
    await click(msg("settings.cleanup.run.button"));
    assert.equal(calls.filter(({ call }) => call === "storage/runCleanup").length, 1);
    assert.match(text(), /one.*2 KB/);
    assert.match(text(), /Second/);

    // Off deletes nothing, so it needs no question.
    await toggle();
    assert.deepEqual(changes().at(-1)?.args, [{ worktreeOnMerge: false }]);
  });
});

void test("old tool calls go only after their own warning", () => {
  let held: object = RULES;
  engine = {
    "storage/cleanup": () => held,
    "storage/lastCleanup": () => null,
    "storage/changeCleanup": (patch: object) => (held = { ...held, ...patch }),
  };
  return mounted(<EngineCleanupRows />, async () => {
    const toggle = async () => {
      await React.act(async () => cleanupSwitch("settings.cleanup.old_tool_calls").click());
      await settle();
    };
    await toggle();
    assert.deepEqual(changes(), []);
    assert.ok(document.body.textContent?.includes(msg("settings.cleanup.old_tool_calls.warning")));
    await click(msg("settings.cleanup.rule.confirm"));
    assert.deepEqual(changes().at(-1)?.args, [{ oldToolCalls: true }]);
    await toggle();
    assert.deepEqual(changes().at(-1)?.args, [{ oldToolCalls: false }]);
  });
});

void test("fewer files that keep a worktree need the confirmation once a rule is on", () => {
  engine = {
    "storage/cleanup": () => ({ ...RULES, worktreeOnMerge: true }),
    "storage/lastCleanup": () => REPORT,
    "storage/changeCleanup": (patch: object) => ({ ...RULES, worktreeOnMerge: true, ...patch }),
  };
  return mounted(<EngineCleanupRows />, async () => {
    await pick("settings.cleanup.keep", msg("settings.cleanup.keep.tracked"));
    assert.deepEqual(changes(), []);
    assert.ok(text().includes(msg("settings.cleanup.keep.tracked.description")));
    await click(msg("settings.cleanup.rule.confirm"));
    assert.deepEqual(changes()[0]?.args, [{ keepWhen: "tracked-changes" }]);
  });
});

void test("the sidebar links and the look of changes are choices of this computer", () => {
  engine = {};
  return mounted(
    <>
      <SidebarLinkRows />
      <DiffDefaultRows />
    </>,
    async () => {
      const flip = (title: Key) => React.act(async () => cleanupSwitch(title).click());
      assert.equal(cleanupSwitch("settings.sidebar.issues").getAttribute("aria-checked"), "true");
      await flip("settings.sidebar.issues");
      await flip("settings.code.diff_space");
      const saved = parseDevicePrefs(window.localStorage.getItem("app.prefs.device"));
      assert.equal(saved.sidebarIssues, false);
      assert.equal(saved.sidebarPullRequests, true);
      assert.equal(saved.diffHideSpace, true);
      assert.ok(text().includes(msg("settings.code.diff_files.auto")));
      assert.ok(text().includes(msg("settings.code.diff_hues.red_green")));
      React.act(() => setDevicePrefs(DEFAULT_DEVICE_PREFS));
    },
  );
});

void test("the way an answer shows goes to the engine, and a refused change keeps the old way", () => {
  let held = { responseStreaming: "paragraph" };
  engine = {
    "chatSettings/get": () => held,
    "chatSettings/change": (patch: object) => (held = { ...held, ...patch }),
  };
  return mounted(<AnswerStreamingRow />, async () => {
    const shown = () => document.querySelector('[role="combobox"]')?.textContent;
    assert.equal(shown(), msg("settings.chat.streaming.paragraph"));
    await pick("settings.chat.streaming", msg("settings.chat.streaming.turn"));
    assert.deepEqual(changes(), [
      { call: "chatSettings/change", args: [{ responseStreaming: "turn" }] },
    ]);
    assert.equal(shown(), msg("settings.chat.streaming.turn"));
    delete engine["chatSettings/change"];
    await pick("settings.chat.streaming", msg("settings.chat.streaming.paragraph"));
    assert.equal(shown(), msg("settings.chat.streaming.turn"));
  });
});

void test("the agents write reports only as the user allows", () => {
  let held = { agentReports: "on-request" };
  engine = {
    "chatSettings/get": () => held,
    "chatSettings/change": (patch: object) => (held = { ...held, ...patch }),
  };
  return mounted(<AgentReportsRow />, async () => {
    const shown = () => document.querySelector('[role="combobox"]')?.textContent;
    assert.equal(shown(), msg("settings.chat.agent_reports.on_request"));
    await pick("settings.chat.agent_reports", msg("settings.chat.agent_reports.off"));
    assert.deepEqual(changes(), [{ call: "chatSettings/change", args: [{ agentReports: "off" }] }]);
    assert.equal(shown(), msg("settings.chat.agent_reports.off"));
  });
});

void test("the engine continues the chats after a restart only when the user turns that on", () => {
  let held = { responseStreaming: "paragraph", continueAfterRestart: false };
  engine = {
    "chatSettings/get": () => held,
    "chatSettings/change": (patch: object) => (held = { ...held, ...patch }),
  };
  return mounted(<ContinueChatsRow />, async () => {
    const flip = async () => {
      await React.act(async () => cleanupSwitch("settings.chat.continue").click());
      await settle();
    };
    const on = () => cleanupSwitch("settings.chat.continue").getAttribute("aria-checked");
    assert.equal(on(), "false");
    await flip();
    assert.deepEqual(changes(), [
      { call: "chatSettings/change", args: [{ continueAfterRestart: true }] },
    ]);
    assert.equal(on(), "true");
    delete engine["chatSettings/change"];
    await flip();
    assert.equal(on(), "true");
  });
});

void test("the database shrinks only after the confirmation, and then the row goes away", () => {
  let shrink: object | null = { minutes: 2, failed: false };
  engine = {
    "storage/database": () => ({ freeBytes: 2048, shrink }),
    "storage/shrinkDatabase": () => ((shrink = null), null),
  };
  const shrinks = () => calls.filter(({ call }) => call === "storage/shrinkDatabase").length;
  return mounted(<DatabaseRow />, async () => {
    const label = msg("settings.database.shrink.button");
    await click(label);
    assert.ok(text().includes(msg("settings.database.shrink.ask")));
    await click(msg("project_actions.cancel"));
    assert.equal(shrinks(), 0);
    await click(label);
    await click(label);
    assert.equal(shrinks(), 1);
    assert.equal(button(label) === undefined, true);
  });
});

void test("the switch of the chat engine asks first, then restarts the app", async () => {
  let on: boolean | null = true;
  let fails = true;
  const set: boolean[] = [];
  Object.assign(dom.window, {
    skynetDesktop: {
      engine: {
        get: async () => on,
        set: async (next: boolean) => {
          set.push(next);
          if (fails) throw new Error("raw words");
        },
      },
    },
  });
  const row = () => document.querySelector<HTMLButtonElement>('[role="switch"]');
  const turn = async () => {
    await React.act(async () => row()!.click());
    await settle();
  };
  try {
    await mounted(<LocalEngineRow />, async () => {
      await turn();
      assert.deepEqual(set, [], "nothing changes before the answer");
      assert.match(text(), /Agents and terminals that run here stop/);
      await click(msg("settings.local_engine.off_confirm"));
      assert.deepEqual(set, [false]);
      assert.ok(text().includes(msg("settings.local_engine.failed")));
      assert.doesNotMatch(text(), /raw words/);
      fails = false;
      await click(msg("settings.local_engine.off_confirm"));
      assert.deepEqual(set, [false, false]);
      assert.equal(button(msg("background_service.cancel"))!.hasAttribute("disabled"), true, "the app restarts now");
    });
    on = false;
    await mounted(<LocalEngineRow />, async () => {
      assert.equal(row()!.getAttribute("aria-checked"), "false");
      await turn();
      await click(msg("settings.local_engine.on_confirm"));
      assert.equal(set.at(-1), true);
    });
    on = null;
    await mounted(<LocalEngineRow />, async () => assert.equal(row(), null));
  } finally {
    Reflect.deleteProperty(dom.window, "skynetDesktop");
  }
  await mounted(<LocalEngineRow />, async () => assert.equal(row(), null));
});
