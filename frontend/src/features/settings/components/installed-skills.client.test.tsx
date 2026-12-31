/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { InstalledSkill } from "@/shared/lib/api";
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
  Window: dom.window.Window,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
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
// The provider-logo styles read these from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
type TestWindow = { __APP_MESSAGES__: unknown; __APP_ENV__?: { localMode?: true } };
const testWindow = dom.window as unknown as TestWindow;
testWindow.__APP_MESSAGES__ = {
  ...buildActiveCatalog("en"),
  "settings.skills.project.all": "All projects",
  "settings.skills.project.description": "The switches apply to all projects, or to one.",
};
testWindow.__APP_ENV__ = { localMode: true };

type Call = { method: string; path: string; body: unknown };
const calls: Call[] = [];
/** The server's answers by method and path, or a function. A route that is not here answers 404. */
let answers: Record<string, unknown> = {};
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(String(input), "https://api.example.test");
  const method = init?.method ?? "GET";
  const path = url.pathname + url.search;
  calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : null });
  const found = answers[`${method} ${path}`];
  const answer = typeof found === "function" ? await found() : found;
  if (answer instanceof Blob) return new Response(answer);
  return new Response(JSON.stringify(answer ?? { detail: "no" }), {
    status: answer === undefined ? 404 : 200,
    headers: { "Content-Type": "application/json" },
  });
}) as typeof fetch;
const changes = () => calls.filter(({ method }) => method !== "GET");

const { createRoot } = await import("react-dom/client");
const { forgetResource } = await import("@/shared/hooks/use-cached-resource");
const { msg } = await import("@/shared/lib/messages");
const { rememberLayout, resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { LocalSkills, SKILLS } = await import("./InstalledSkills");

const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 0)));
/** Wait until a check passes: a dialog mounts and leaves over some frames. */
async function until<T>(what: string, check: () => T | null | undefined | false): Promise<T> {
  for (let turn = 0; turn < 200; turn += 1) {
    const found = check();
    if (found) return found;
    await React.act(() => new Promise<void>((done) => setTimeout(done, 10)));
  }
  throw new Error(`Not on the page: ${what}`);
}

const button = (name: string, root: ParentNode = document) =>
  [...root.querySelectorAll<HTMLElement>("button")].find(
    (node) => (node.getAttribute("aria-label") ?? node.textContent?.trim()) === name,
  );
const dialog = (text: string) =>
  [...document.querySelectorAll<HTMLElement>('[role="dialog"], [role="alertdialog"]')].find(
    (node) => node.textContent?.includes(text),
  );

async function click(name: string, root?: ParentNode) {
  const target = await until(name, () => button(name, root));
  await React.act(async () => target.click());
  await settle();
}

const typeInto = (input: HTMLInputElement, value: string) =>
  React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
      input,
      value,
    );
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });

after(() => dom.window.close());

let unmount: (() => Promise<void>) | null = null;
afterEach(async () => {
  await unmount?.();
  unmount = null;
  document.body.replaceChildren();
});

async function mount(node: React.ReactElement) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  await settle();
  unmount = () => React.act(async () => root.unmount());
  return container;
}

const skill = (name: string, more: Partial<InstalledSkill> = {}): InstalledSkill => ({
  id: name,
  name,
  description: `What ${name} does`,
  path: `~/.claude/skills/${name}`,
  sources: [{ slug: "claude-code", name: "Claude Code" }],
  enabled: true,
  editable: true,
  deletable: true,
  ...more,
});

/** Set the system that the browser reports. */
const onSystem = (userAgent: string) =>
  Object.defineProperty(dom.window.navigator, "userAgent", {
    configurable: true,
    value: userAgent,
  });

/** Open a skill from its row and return its dialog. */
async function openSkill(name: string) {
  const row = await until("the row", () =>
    [...document.querySelectorAll<HTMLElement>("button")].find((node) =>
      node.textContent?.includes(`What ${name} does`),
    ),
  );
  await React.act(async () => row.click());
  return until("the skill", () => dialog(`~/.claude/skills/${name}`));
}

let turn = 0;
let name = "";
beforeEach(() => {
  forgetResource(SKILLS);
  calls.length = 0;
  // The read-ahead runs one time for each id.
  name = `tidy${(turn += 1)}`;
  onSystem("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)");
  answers = {
    "GET /local/engine/status": { state: "off" },
    "GET /local/skills/installed": { skills: [skill(name)] },
    [`GET /local/skills/installed/${name}`]: { files: ["SKILL.md", "run.py"] },
    [`GET /local/skills/installed/${name}/file?path=SKILL.md&raw=false`]: {
      text: "Body <!-- hidden -->\n\n[site](https://a.example) [near](other.md) [bad](javascript:x)",
    },
    [`GET /local/skills/installed/${name}/file?path=run.py&raw=false`]: { text: "print(1)" },
  };
});

void test("a skill opens in the editor and in the file manager on a Mac and on Windows", async () => {
  for (const [system, reveal] of [
    ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", "Open in Finder"],
    ["Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Show in folder"],
  ] as const) {
    onSystem(system);
    calls.length = 0;
    await mount(<LocalSkills />);
    const view = await openSkill(name);
    await click("Open in editor", view);
    await click(reveal, view);
    assert.deepEqual(
      changes().map(({ path }) => path),
      [false, true].map((value) => `/local/skills/installed/${name}/open?reveal=${value}`),
      system,
    );
    await unmount!();
    unmount = null;
    document.body.replaceChildren();
  }
});

void test("a list that was empty waits as its one empty line", async () => {
  rememberLayout(SKILLS, 0);
  answers["GET /local/skills/installed"] = () => new Promise(() => {});
  try {
    await mount(<LocalSkills />);
    assert.ok(!document.querySelector("[aria-hidden] li"));
    assert.ok(document.body.textContent!.includes(msg("settings.skills.empty")));
  } finally {
    localStorage.clear();
    resetLayoutHintsForTests();
  }
});

void test("Linux has no open actions, as it has no one safe way to open a file", async () => {
  onSystem("Mozilla/5.0 (X11; Linux x86_64)");
  await mount(<LocalSkills />);
  const view = await openSkill(name);
  await until("the copy button", () => button("Copy", view));
  assert.ok(!button("Open in editor", view));
  assert.ok(!button("Show in folder", view));
});

void test("the text of a skill hides its comments and links only to the web", async () => {
  await mount(<LocalSkills />);
  const view = await openSkill(name);
  await until("the text", () => view.textContent?.includes("Body"));
  assert.ok(!view.textContent!.includes("hidden"));
  assert.deepEqual(
    [...view.querySelectorAll("a")].map((link) => link.getAttribute("href")),
    ["https://a.example"],
  );
  await click("run.py", view);
  await until("the code", () => view.querySelector("pre")?.textContent === "print(1)");
});

void test("a delete asks first, and a delete that fails keeps the skill", async () => {
  await mount(<LocalSkills />);
  await click(`Delete ${name}`);
  const ask = await until("the question", () => dialog("Delete this skill?"));
  assert.deepEqual(changes(), []);
  await click("Delete", ask);
  assert.deepEqual(
    changes().map(({ method, path }) => `${method} ${path}`),
    [`DELETE /local/skills/installed/${name}`],
  );
  assert.ok(dialog("Delete this skill?"));

  answers[`DELETE /local/skills/installed/${name}`] = { deleted: true };
  await click("Delete", ask);
  await until("no skill", () => !button(`Delete ${name}`));
});

void test("a skill that another owner manages has no switch and no delete", async () => {
  answers["GET /local/skills/installed"] = {
    skills: [skill(name, { editable: false, deletable: false })],
  };
  await mount(<LocalSkills />);
  const knob = await until("the switch", () => button(`Turn ${name} on or off`));
  assert.ok((knob as HTMLButtonElement).disabled);
  assert.ok(!button(`Delete ${name}`));
});

void test("a switch that fails goes back, and a search with no match says so", async () => {
  const container = await mount(<LocalSkills />);
  await click(`Turn ${name} on or off`);
  assert.equal(changes()[0]?.path, `/local/skills/installed/${name}/enabled?value=false`);
  await until(
    "the old value",
    () => button(`Turn ${name} on or off`)?.getAttribute("aria-checked") === "true",
  );
  await typeInto(container.querySelector("input")!, "nothing");
  await until("the empty list", () => container.querySelector('[role="status"]'));
  assert.ok(!button(`Delete ${name}`));
});

/** Answer as an engine that keeps the switch, with these names off. */
function engineWith(off: string[]) {
  answers["GET /local/engine/status"] = { state: "ready" };
  answers["POST /local/engine/v1/skills/disabled"] = () => ({ result: off });
  answers["POST /local/engine/v1/skills/setEnabled"] = () => {
    const [skillName, enabled] = (calls.at(-1)!.body as { args: [string, boolean] }).args;
    off = off.filter((entry) => entry.toLowerCase() !== skillName.toLowerCase());
    if (!enabled) off.push(skillName);
    return { result: off };
  };
}
const isOn = () => button(`Turn ${name} on or off`)?.getAttribute("aria-checked") === "true";
const switched = () => calls.filter(({ path }) => path.endsWith("/setEnabled"));
const renamed = () => calls.filter(({ path }) => path.includes("/enabled?value="));

void test("the engine keeps the switch, and the file of the skill stays as it is", async () => {
  engineWith([]);
  await mount(<LocalSkills />);
  await until("the switch", isOn);
  await click(`Turn ${name} on or off`);
  await until("off", () => !isOn());
  assert.deepEqual(switched()[0]?.body, { args: [name, false] });
  await click(`Turn ${name} on or off`);
  await until("on", isOn);
  assert.deepEqual(switched()[1]?.body, { args: [name, true] });
  assert.equal(renamed().length, 0);
});

void test("a skill that the engine holds off shows as off, also one of another owner", async () => {
  answers["GET /local/skills/installed"] = {
    skills: [skill(name, { editable: false, deletable: false })],
  };
  engineWith([name.toUpperCase()]);
  await mount(<LocalSkills />);
  await until("the switch", () => {
    const knob = button(`Turn ${name} on or off`) as HTMLButtonElement | undefined;
    return knob && !knob.disabled && !isOn();
  });
  await click(`Turn ${name} on or off`);
  await until("on", isOn);
  assert.equal(renamed().length, 0);
});

void test("a skill with a file that is off gets its file back", async () => {
  answers["GET /local/skills/installed"] = { skills: [skill(name, { enabled: false })] };
  answers[`PUT /local/skills/installed/${name}/enabled?value=true`] = { enabled: true };
  engineWith([]);
  await mount(<LocalSkills />);
  await until("the switch", () => {
    const knob = button(`Turn ${name} on or off`) as HTMLButtonElement | undefined;
    return knob && !knob.disabled;
  });
  await click(`Turn ${name} on or off`);
  await until("on", isOn);
  assert.equal(renamed().length, 1);
});

void test("a switch that the engine refuses goes back", async () => {
  engineWith([]);
  delete answers["POST /local/engine/v1/skills/setEnabled"];
  await mount(<LocalSkills />);
  await until("the switch", isOn);
  await click(`Turn ${name} on or off`);
  await until("the answer", () => switched().length === 1 && isOn());
  assert.equal(renamed().length, 0);
});

void test("the sync button of one skill switches only that skill, after the user agrees", async () => {
  const other = `${name}-other`;
  const state = (skills: Record<string, boolean>, more: Record<string, unknown> = {}) => ({
    on: true,
    syncing: false,
    synced_at: null,
    error: null,
    waiting: [],
    skipped: [],
    copies: [],
    choice: { all: false, skills, all_plugins: false, plugins: {} },
    plugins: {},
    ...more,
  });
  forgetResource("local:skills-sync");
  answers["GET /local/skills/installed"] = { skills: [skill(name), skill(other)] };
  answers["GET /local/skills-sync"] = state({ [other]: true });
  answers[`GET /local/skills-sync/preview?kind=skill&name=${name}`] = {
    send: [{ name, digest: "one", secret: false }],
    skipped: [],
    plugins: [],
  };
  // The other skill stays on, and the new one has no room.
  answers["PUT /local/skills-sync"] = state(
    { [other]: true, [name]: true },
    { skipped: [{ name, reason: "full" }] },
  );
  const label = (text: string) => `Sync \u2068${text}\u2069 with the web`;
  const syncs = (text: string) => `\u2068${text}\u2069 syncs with the web. Click to stop.`;
  await mount(<LocalSkills />);
  await until("the other skill, on", () => button(syncs(other)));
  await click(label(name));
  const ask = await until("the question", () => dialog("These skills will be sent"));
  assert.deepEqual(changes(), []);
  await click("Turn on", ask);
  assert.deepEqual(changes(), [
    {
      method: "PUT",
      path: "/local/skills-sync",
      body: { on: true, approved: [], target: { kind: "skill", name } },
    },
  ]);
  await until("the reason", () =>
    [...document.querySelectorAll("button")].some((node) =>
      node.getAttribute("aria-label")?.includes("your account has no room"),
    ),
  );
  await click(syncs(other));
  assert.deepEqual(changes()[1]?.body, {
    on: false,
    approved: [],
    target: { kind: "skill", name: other },
  });
});

const runningSync = (skills: Record<string, boolean>, more: Record<string, unknown> = {}) => ({
  on: true,
  syncing: false,
  synced_at: null,
  error: null,
  waiting: [],
  skipped: [],
  copies: [],
  choice: { all: false, skills, all_plugins: false, plugins: {} },
  plugins: {},
  ...more,
});
const syncButtonOf = (text: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find((node) =>
    /syncs? with the web|did not sync|^Sync /i.test(node.getAttribute("aria-label") ?? "")
      ? node.getAttribute("aria-label")!.includes(`\u2068${text}\u2069`)
      : false,
  );

void test("a skill that is off has no sync button, and each button says if the sync is on", async () => {
  forgetResource("local:skills-sync");
  const [off, full, idle] = [`${name}-off`, `${name}-full`, `${name}-idle`];
  answers["GET /local/skills/installed"] = {
    skills: [skill(name), skill(off, { enabled: false }), skill(full), skill(idle)],
  };
  answers["GET /local/skills-sync"] = runningSync(
    { [name]: true, [off]: true, [full]: true },
    { skipped: [{ name: full, reason: "full" }] },
  );
  await mount(<LocalSkills />);
  await until("the state", () => syncButtonOf(name));
  assert.ok(button(`Turn ${off} on or off`));
  assert.ok(!syncButtonOf(off));
  // The reason replaces the state in the name of this button.
  assert.ok(!syncButtonOf(full)!.getAttribute("aria-label")!.includes("Click to stop"));
  assert.deepEqual(
    [name, full, idle].map((text) => syncButtonOf(text)!.getAttribute("aria-pressed")),
    ["true", "true", "false"],
  );
});

void test("while the switch for all changes, the button of each skill waits too", async () => {
  forgetResource("local:skills-sync");
  answers["GET /local/skills/installed"] = { skills: [skill(name)] };
  answers["GET /local/skills-sync"] = {
    ...runningSync({}),
    choice: { all: true, skills: {}, all_plugins: true, plugins: {} },
  };
  answers["PUT /local/skills-sync"] = runningSync({});
  const real = globalThis.fetch;
  let open = () => {};
  const gate = new Promise<void>((done) => (open = done));
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "PUT") await gate;
    return real(input, init);
  }) as typeof fetch;
  try {
    await mount(<LocalSkills />);
    await until("the state", () => syncButtonOf(name));
    assert.equal(syncButtonOf(name)!.disabled, false);
    await click("Sync skills with the web");
    assert.equal(syncButtonOf(name)!.disabled, true);
    open();
    await until("the end", () => syncButtonOf(name)?.disabled === false);
  } finally {
    open();
    globalThis.fetch = real;
  }
});

/** Answer with one project on this computer that has these skill switches of its own. */
function projectWith(own: Record<string, boolean>) {
  answers["GET /agent/conversations?previews=false"] = [
    { id: "c1", workspace: { repo_provider: "local", repo_path: "/code/shop" } },
  ];
  answers["POST /local/engine/v1/skills/ofFolder"] = () => ({ result: own });
  answers["POST /local/engine/v1/skills/setOfFolder"] = () => {
    const [{ name: changed, on }] = (
      calls.at(-1)!.body as { args: [{ name: string; on: boolean | null }] }
    ).args;
    own = Object.fromEntries(
      Object.entries(own).filter(([each]) => each.toLowerCase() !== changed.toLowerCase()),
    );
    if (on !== null) own[changed] = on;
    return { result: own };
  };
}
async function pickProject(option: string) {
  const keydown = (target: HTMLElement, key: string) =>
    React.act(async () => {
      target.focus();
      target.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true }));
    });
  await keydown(
    await until("the projects", () => document.querySelector<HTMLElement>('[role="combobox"]')),
    "ArrowDown",
  );
  await keydown(
    await until(option, () =>
      [...document.querySelectorAll<HTMLElement>('[role="option"]')].find(
        (node) => node.textContent === option,
      ),
    ),
    "Enter",
  );
  await settle();
}
const ofProject = () =>
  calls
    .filter(({ path }) => path.endsWith("/setOfFolder"))
    .map(({ body }) => (body as { args: unknown[] }).args[0]);

void test("a skill goes off for one project only, and follows the general switch again", async () => {
  engineWith([]);
  projectWith({});
  await mount(<LocalSkills />);
  await pickProject("shop");
  await until("on", isOn);
  await click(`Turn ${name} on or off`);
  await until("off", () => !isOn());
  await pickProject("All projects");
  await until("on everywhere else", isOn);
  await pickProject("shop");
  await until("off in the project", () => !isOn());
  await click(`Turn ${name} on or off`);
  await until("on", isOn);
  assert.deepEqual(ofProject(), [
    { folder: "/code/shop", name, on: false },
    { folder: "/code/shop", name, on: null },
  ]);
  assert.equal(switched().length, 0);
});

void test("a project keeps a skill on that is off everywhere else", async () => {
  engineWith([name]);
  projectWith({ [name.toUpperCase()]: true });
  await mount(<LocalSkills />);
  await until("off", () => button(`Turn ${name} on or off`) && !isOn());
  await pickProject("shop");
  await until("on in the project", isOn);
});

void test("the switches of a project wait while they did not load, and the retry loads them", async () => {
  engineWith([]);
  projectWith({ [name]: false });
  const good = answers["POST /local/engine/v1/skills/ofFolder"];
  delete answers["POST /local/engine/v1/skills/ofFolder"];
  const container = await mount(<LocalSkills />);
  await pickProject("shop");
  await until("the error", () => container.textContent?.includes(msg("settings.skills.load_failed")));
  assert.ok((button(`Turn ${name} on or off`) as HTMLButtonElement).disabled);
  answers["POST /local/engine/v1/skills/ofFolder"] = good;
  await click(msg("settings.retry"));
  await until("off in the project", () => !isOn());
  assert.ok(!(button(`Turn ${name} on or off`) as HTMLButtonElement).disabled);
});

void test("without an engine there is no choice of a project", async () => {
  projectWith({});
  answers["GET /local/engine/status"] = { state: "off" };
  const container = await mount(<LocalSkills />);
  await until("the switch", isOn);
  assert.equal(container.querySelector('[role="combobox"]'), null);
});
