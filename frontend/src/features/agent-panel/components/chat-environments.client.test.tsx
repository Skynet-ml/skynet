/*
 * Mounts the web chat's environment controls in jsdom: the project menu, the
 * settings form and the start steps. chat-environments.render.test.ts runs this
 * file through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test, type TestContext } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

import type { ChatEnvironment } from "@/shared/lib/api";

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

const { createRoot } = await import("react-dom/client");
const { WorkspaceChip } = await import("./WorkspaceChip");
const { StartSteps } = await import("./StartSteps");
const { useChatEnvironment } = await import("../hooks/use-chat-environment");

after(() => dom.window.close());

const DEFAULT: ChatEnvironment = {
  id: "env-default",
  name: "Default",
  is_default: true,
  setup_script: "",
  variables: "",
  network_level: "none",
  allow_package_managers: false,
  allowed_hosts: [],
  image: null,
  dockerfile: null,
  repository_config: { instructions: true, skills: true, hooks: false, mcp_servers: false },
  saved_at: null,
  setup: null,
};
const PYTHON: ChatEnvironment = {
  ...DEFAULT,
  id: "env-python",
  name: "Python",
  is_default: false,
  setup_script: "pip install rich",
  network_level: "limited",
  allowed_hosts: ["pypi.org"],
};

interface Call {
  method: string;
  path: string;
  body: unknown;
}

/** Answer the environment routes from memory and keep the calls. */
function serve(rows: ChatEnvironment[], refuse?: string) {
  const calls: Call[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), "https://example.test").pathname.replace(
      /^.*\/agent/,
      "/agent",
    );
    const method = init?.method ?? "GET";
    const body = init?.body ? (JSON.parse(String(init.body)) as Partial<ChatEnvironment>) : null;
    calls.push({ method, path, body });
    const json = (value: unknown, status = 200) =>
      new Response(JSON.stringify(value), {
        status,
        headers: { "content-type": "application/json" },
      });
    if (method === "GET") return json({ environments: rows });
    if (refuse) return json({ detail: refuse }, 400);
    if (path.endsWith("/archive")) return new Response(null, { status: 204 });
    if (path.endsWith("/setup"))
      return json({
        ...rows.find((row) => path.includes(row.id)),
        setup: {
          state: "failed",
          reason: "The script ended with code 7.",
          output: "no such package",
          at: "2026-12-24T00:00:00Z",
        },
      });
    const saved = { ...PYTHON, id: path.split("/")[3] ?? "env-new", ...body };
    return json(saved, method === "POST" ? 201 : 200);
  }) as typeof fetch;
  return calls;
}

const settle = () => React.act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
const button = (label: string) =>
  [...document.body.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => b.textContent === label,
  );
const click = async (label: string) => {
  const found = button(label);
  assert.ok(found, `no button "${label}"`);
  await React.act(async () => found.click());
  await settle();
};
const field = (label: string) => {
  const id = [...document.querySelectorAll("label")].find((l) => l.textContent === label)?.htmlFor;
  const found = id ? document.getElementById(id) : null;
  assert.ok(found, `no field "${label}"`);
  return found as HTMLInputElement | HTMLTextAreaElement;
};
const fill = (label: string, value: string) =>
  React.act(async () => {
    const input = field(label);
    const proto =
      input.tagName === "TEXTAREA" ? dom.window.HTMLTextAreaElement : dom.window.HTMLInputElement;
    Object.getOwnPropertyDescriptor(proto.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });

async function render(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  return {
    container,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

/** The project chip of a web chat with its menu open. */
async function openMenu(value: string | null, withEnvironments = true) {
  const picked: Array<string | null> = [];
  const view = await render(
    <WorkspaceChip
      value={null}
      onChange={() => {}}
      allowFolder={false}
      chats={[]}
      environment={withEnvironments ? { value, onChange: (id) => picked.push(id) } : undefined}
    />,
  );
  await React.act(async () =>
    view.container
      .querySelector<HTMLButtonElement>('button[aria-label^="Project for this chat"]')!
      .click(),
  );
  await settle();
  return { ...view, picked };
}

/** The marked environment; the project rows above mark their own current one. */
const currentName = () =>
  [...document.querySelectorAll('button[aria-current="true"]')].at(-1)?.textContent;

for (const [value, name, choose, sent] of [
  [null, "Default", "Python", "env-python"],
  ["env-python", "Python", "Default", null],
] as const) {
  void test(`the menu marks ${name} and picks ${choose}`, async () => {
    serve([DEFAULT, PYTHON]);
    const view = await openMenu(value);
    try {
      assert.equal(currentName(), name);
      await click(choose);
      assert.deepEqual(view.picked, [sent]);
    } finally {
      await view.unmount();
    }
  });
}

void test("a chat whose environment is archived says so and can pick another one", async () => {
  serve([DEFAULT, PYTHON]);
  const view = await openMenu("env-old");
  try {
    const marked = [...document.querySelectorAll('[aria-current="true"]')].at(-1);
    assert.equal(marked?.textContent, "Archived environment");
    assert.equal(marked?.closest("button"), null, "it cannot be picked");
    assert.equal(button("Environment settings…"), undefined);
    await click("Python");
    assert.deepEqual(view.picked, ["env-python"]);
  } finally {
    await view.unmount();
  }
});

void test("a chat with no environments asks the server for none", async () => {
  const calls = serve([DEFAULT]);
  const view = await openMenu(null, false);
  try {
    assert.equal(button("New environment…"), undefined);
    assert.deepEqual(calls, []);
  } finally {
    await view.unmount();
  }
});

void test("a new environment is saved with its settings and becomes the chat's", async () => {
  const calls = serve([DEFAULT]);
  const view = await openMenu(null);
  try {
    await click("New environment…");
    assert.match(document.body.textContent ?? "", /all code in the sandbox can read them/);
    assert.equal(button("Archive"), undefined);
    assert.equal(button("Save")!.disabled, true, "a name is needed");
    await fill("Name", " Node ");
    await fill("Allowed hosts", "registry.npmjs.org\n\n*.npmjs.org\n");
    await fill("Environment variables", "LOG=1");
    await fill("Setup script", "npm i -g serve");
    await fill("Your own image", "node:22");
    await fill("Dockerfile", "FROM node:22");
    assert.equal(button("Save")!.disabled, true, "only one of image and Dockerfile");
    await fill("Dockerfile", "");
    await click("Save");
    assert.deepEqual(calls.at(-1), {
      method: "POST",
      path: "/agent/environments",
      body: {
        name: "Node",
        setup_script: "npm i -g serve",
        variables: "LOG=1",
        network_level: "limited",
        allow_package_managers: true,
        allowed_hosts: ["registry.npmjs.org", "*.npmjs.org"],
        image: "node:22",
        dockerfile: null,
        repository_config: { instructions: true, skills: true, hooks: false, mcp_servers: false },
      },
    });
    assert.deepEqual(view.picked, ["env-new"]);
    assert.equal(document.querySelector('[role="dialog"]'), null);
  } finally {
    await view.unmount();
  }
});

/** What the form of an environment sends after `change`. */
async function savedBody(environment: ChatEnvironment, change: () => Promise<void>) {
  const calls = serve([DEFAULT, environment]);
  const view = await openMenu(environment.is_default ? null : environment.id);
  try {
    await click("Environment settings…");
    await change();
    await click("Save");
    assert.equal(calls.at(-1)?.method, "PUT");
    return calls.at(-1)!.body as ChatEnvironment;
  } finally {
    await view.unmount();
  }
}
const packageSwitch = () =>
  document.querySelector<HTMLButtonElement>('button[role="switch"][id$="-packages"]');
const hostsShown = () =>
  [...document.querySelectorAll("label")].some((label) => label.textContent === "Allowed hosts");

for (const [label, level, hint] of [
  ["None", "none", /cannot reach any host/],
  ["Full", "full", /public/i],
] as const) {
  void test(`the ${label} level hides the hosts, is saved, and keeps the list for later`, async () => {
    const body = await savedBody(PYTHON, async () => {
      assert.ok(hostsShown() && packageSwitch());
      await click(label);
      assert.equal(hostsShown(), false);
      assert.equal(packageSwitch(), null);
      assert.match(document.querySelector('[id$="-level-hint"]')?.textContent ?? "", hint);
    });
    assert.equal(body.network_level, level);
    assert.deepEqual(body.allowed_hosts, ["pypi.org"]);
  });
}

void test("package managers can be turned on for a limited environment that has them off", async () => {
  const body = await savedBody(PYTHON, async () => {
    assert.equal(packageSwitch()!.getAttribute("aria-checked"), "false");
    await React.act(async () => packageSwitch()!.click());
  });
  assert.equal(body.allow_package_managers, true);
});

void test("saving an environment with no network gives it none", async () => {
  const body = await savedBody(DEFAULT, async () => {
    assert.equal(hostsShown(), false);
    await fill("Name", "Base");
  });
  assert.deepEqual([body.network_level, body.allow_package_managers], ["none", false]);
});

for (const [id, reason] of [
  ["traffic", /2 GB.*Send a message to continue/],
  ["traffic_unknown", /could not measure.*Send a message to continue/],
] as const) {
  void test(`a box that stopped for ${id} says how to continue`, async () => {
    const view = await render(<StartSteps streaming steps={[{ id, state: "failed" }]} />);
    try {
      assert.match(view.container.textContent ?? "", reason);
    } finally {
      await view.unmount();
    }
  });
}

void test("the settings say that less network access stops running programs", async () => {
  await savedBody(PYTHON, async () => {
    assert.match(document.body.textContent ?? "", /remove access, open sandboxes restart/);
  });
});

void test("the switches show the saved choice, and a save sends each change", async () => {
  const calls = serve([
    DEFAULT,
    {
      ...PYTHON,
      repository_config: { instructions: true, skills: false, hooks: true, mcp_servers: false },
    },
  ]);
  const view = await openMenu("env-python");
  try {
    await click("Environment settings…");
    const group = document.querySelector('[role="group"][aria-labelledby$="-repository"]')!;
    const named = (id: string | null) => document.getElementById(id ?? "")?.textContent ?? "";
    assert.equal(named(group.getAttribute("aria-labelledby")), "Loaded from the repository");
    assert.match(
      named(group.getAttribute("aria-describedby")),
      /Hooks and MCP servers are programs from the repository that run in the sandbox/,
    );
    const switches = () => [...group.querySelectorAll<HTMLButtonElement>('[role="switch"]')];
    const shown = () =>
      switches().map((item) => [
        item.getAttribute("aria-label"),
        item.getAttribute("aria-checked"),
      ]);
    assert.deepEqual(shown(), [
      ["Instructions", "true"],
      ["Skills, commands and agents", "false"],
      ["Hooks", "true"],
      ["MCP servers", "false"],
    ]);
    for (const item of switches())
      assert.notEqual(named(item.getAttribute("aria-describedby")), "", "each switch has its help");
    for (const index of [0, 2, 3]) await React.act(async () => switches()[index]!.click());
    assert.deepEqual(
      shown().map(([, checked]) => checked),
      ["false", "false", "false", "true"],
    );
    await click("Save");
    assert.deepEqual((calls.at(-1)?.body as ChatEnvironment).repository_config, {
      instructions: false,
      skills: false,
      hooks: false,
      mcp_servers: true,
    });
  } finally {
    await view.unmount();
  }
});

void test("the setup runs with the saved settings and shows its failure", async () => {
  const calls = serve([DEFAULT, PYTHON]);
  const view = await openMenu("env-python");
  try {
    await click("Environment settings…");
    await fill("Setup script", "exit 7");
    await click("Run setup");
    assert.deepEqual(
      calls.slice(-2).map((call) => `${call.method} ${call.path}`),
      ["PUT /agent/environments/env-python", "POST /agent/environments/env-python/setup"],
    );
    const shown = document.querySelector('[data-setup-state="failed"]')?.textContent ?? "";
    assert.match(shown, /The setup failed\..*no such package.*code 7/s);
    assert.deepEqual(view.picked, [], "an edit does not pick again");
  } finally {
    await view.unmount();
  }
});

void test("a refused save keeps the form open with the server's words", async () => {
  serve([DEFAULT, PYTHON], "Line 2 is not NAME=value.");
  const view = await openMenu("env-python");
  try {
    await click("Environment settings…");
    await click("Save");
    assert.match(document.querySelector('[role="alert"]')?.textContent ?? "", /Line 2/);
    assert.ok(document.querySelector('[role="dialog"]'));
  } finally {
    await view.unmount();
  }
});

void test("the chat of an archived environment goes back to the default one", async () => {
  const calls = serve([DEFAULT, PYTHON]);
  const view = await openMenu("env-python");
  try {
    await click("Environment settings…");
    await click("Archive");
    const confirm = [...document.querySelectorAll<HTMLButtonElement>("button")]
      .filter((b) => b.textContent === "Archive")
      .at(-1)!;
    await React.act(async () => confirm.click());
    await settle();
    assert.equal(calls.at(-1)?.path, "/agent/environments/env-python/archive");
    assert.deepEqual(view.picked, [null]);
  } finally {
    await view.unmount();
  }
});

void test("the start steps show each state, the kind of setup and the failure's text", async () => {
  const steps = (streaming: boolean) => (
    <StartSteps
      streaming={streaming}
      steps={[
        { id: "repository", state: "done" },
        { id: "setup", state: "done", savedCopy: true },
        { id: "sandbox", state: "active" },
        { id: "agent", state: "waiting" },
      ]}
    />
  );
  const states = (root: HTMLElement) =>
    [...root.querySelectorAll<HTMLElement>("[data-step]")].map((li) => li.dataset.state);
  const live = await render(steps(true));
  const stopped = await render(steps(false));
  const failed = await render(
    <StartSteps
      streaming
      steps={[
        { id: "setup", state: "failed", fresh: true, problem: "apt-get: not found" },
        { id: "sandbox", state: "skipped" },
      ]}
    />,
  );
  try {
    assert.deepEqual(states(live.container), ["done", "done", "active", "waiting"]);
    assert.match(live.container.textContent ?? "", /Start from the saved setup/);
    assert.deepEqual(states(stopped.container), ["done", "done", "stopped", "waiting"]);
    assert.deepEqual(states(failed.container), ["failed", "skipped"]);
    assert.match(
      failed.container.textContent ?? "",
      /some minutes.*\(Failed\).*apt-get: not found/s,
    );
  } finally {
    for (const view of [live, stopped, failed]) await view.unmount();
  }
});

void test("a new chat keeps its environment when it gets its id; a refused change goes back", async () => {
  let environment!: ReturnType<typeof useChatEnvironment>;
  const saves: Array<[string, string | null]> = [];
  function Probe() {
    environment = useChatEnvironment({
      conversations: [],
      save: async (id, next) => {
        saves.push([id, next]);
        return false;
      },
    });
    return null;
  }
  const view = await render(<Probe />);
  try {
    await React.act(async () => environment.change(null, "env-python"));
    assert.equal(environment.draft, "env-python");
    assert.deepEqual(saves, []);
    await React.act(async () => environment.adopt("chat-1"));
    assert.equal(environment.draft, null, "the next new chat starts with the default");
    assert.equal(environment.of("chat-1"), "env-python");
    assert.equal(environment.of("chat-2"), null);
    await React.act(async () => environment.change("chat-1", null));
    await settle();
    assert.deepEqual(saves, [["chat-1", null]]);
    assert.equal(environment.of("chat-1"), "env-python");
  } finally {
    await view.unmount();
  }
});

/** A clock that the test moves, for the progress of a long wait. */
function clock(t: TestContext) {
  let now = 0;
  t.mock.timers.enable({ apis: ["setInterval"] });
  t.mock.method(performance, "now", () => now);
  return (ms: number) =>
    React.act(async () => {
      now += ms;
      t.mock.timers.tick(ms);
    });
}

void test("the step at work shows its progress, and a step that ends teaches the next start", async (t) => {
  const pass = clock(t);
  const startedAt = Date.now();
  const step = (state: "active" | "done", key = "live") => (
    <StartSteps
      key={key}
      streaming
      steps={[{ id: "sandbox", state, ...(key === "live" ? { startedAt } : {}) }]}
    />
  );
  const text = () => document.body.textContent ?? "";
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  // A chat that opens in the middle of a step does not see its whole time, so it teaches nothing.
  await React.act(async () => root.render(step("active", "joined")));
  await pass(3000);
  await React.act(async () => root.render(step("done", "joined")));
  // The first step of a live start is at work from the first event, and its start is known.
  await React.act(async () => root.render(step("active")));
  await pass(8000);
  assert.match(text(), /0:08/);
  assert.doesNotMatch(text(), /%/);
  await React.act(async () => root.render(step("done")));
  assert.doesNotMatch(text(), /0:08/);
  await React.act(async () => root.render(step("active")));
  await pass(2000);
  assert.match(text(), /\d+%/);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a setup that saves its copy teaches the next setup", async (t) => {
  const pass = clock(t);
  const startedAt = Date.now();
  const setup = (state: "active" | "done") => (
    <StartSteps
      streaming
      steps={[{ id: "setup", state, startedAt, ...(state === "done" ? { savedCopy: true } : {}) }]}
    />
  );
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await React.act(async () => root.render(setup("active")));
  await pass(20_000);
  assert.doesNotMatch(container.textContent ?? "", /%/);
  await React.act(async () => root.render(setup("done")));
  await React.act(async () => root.render(setup("active")));
  await pass(6000);
  assert.match(container.textContent ?? "", /about 15 sec left/);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("the environment list keeps its New button while it loads and after it fails", async () => {
  let fail: () => void = () => {};
  globalThis.fetch = (() =>
    new Promise((_, reject) => {
      fail = () => reject(new Error("offline"));
    })) as typeof fetch;
  const view = await openMenu(null);
  try {
    assert.ok(document.querySelector(".react-loading-skeleton"), "the rows show as bones");
    assert.ok(button("New environment…"));
    await React.act(async () => fail());
    await settle();
    assert.ok(document.querySelector('[role="alert"]'));
    assert.equal(document.querySelector(".react-loading-skeleton"), null);
    assert.ok(button("New environment…"));
  } finally {
    await view.unmount();
  }
});
