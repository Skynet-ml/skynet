/*
 * Mounts the rules, the model APIs and the settings of one project, with a fake backend and engine.
 * text-rules.render.test.ts runs this file through jiti, because node --test cannot load .tsx.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const texts = buildActiveCatalog("en") as unknown as Record<string, string>;
const text = (key: string) => texts[key]!;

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
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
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
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

const STYLE = { mode: "repo_conventions", instructions: "", useTemplates: true };
const RULES = {
  titleInstructions: "",
  commitModel: null as object | null,
  commitStyle: STYLE,
  branchMode: "static",
  branchPrefix: "",
  branchInstructions: "",
  autoPull: false,
  removeAgentCredits: false,
};
const PROJECT = {
  rules: {
    ...RULES,
    doneAfterDays: 3 as number | null,
    doneOnMerge: true,
    keepWithPullRequest: true,
    textModel: { account: "claudeAgent", model: "opus" },
    guideModel: null,
    guideInstructions: "",
    permissionMode: "auto",
    responseStreaming: "paragraph",
    continueAfterRestart: false,
    startFromRemote: false,
    submodules: null,
    worktreeCleanup: {
      keepWhen: "any-local-files",
      worktreeAfterDays: null,
      worktreeSettledAfterDays: null,
      worktreeOnMerge: false,
      worktreeOnDelete: false,
      worktreeUnchanged: false,
    },
    accounts: { claudeAgent: true, codex: true } as Record<string, boolean>,
  },
  own: ["doneOnMerge"],
};
const OWN = {
  id: "gen-1",
  name: "Home server",
  kind: "openaiCompatible",
  url: "http://localhost:9/v1",
  hasKey: true,
  enabled: true,
  models: [{ id: "tiny", name: "Tiny" }],
  failed: false,
};

/** The fake engine behind the backend's local-engine routes. */
const engine = {
  state: "ready",
  rules: RULES as Record<string, unknown>,
  project: PROJECT as { rules: Record<string, unknown>; own: string[] },
  generators: [OWN] as object[],
  sources: [] as object[],
  /** The answer of a route that fails. */
  fail: {} as Record<string, { code: string; message: string }>,
  fallback: null as object | null,
  projectModel: null as object | null,
  repositories: [] as object[],
  suggested: [] as object[],
  /** A second agent that is ready to write. */
  second: null as { readsFolder: boolean } | null,
  calls: [] as Array<[string, unknown[]]>,
};
const START = { ...engine };
const CLIS = [
  {
    account: "claudeAgent",
    installed: true,
    models: [
      { id: "opus", name: "Opus", options: [] },
      { id: "haiku", name: "Haiku", options: [] },
    ],
  },
];
const tracked = (name: string, found: boolean) => ({
  name,
  path: `/work/${name}`,
  state: "git",
  found,
  hasCommits: true,
});
const READS = new Set(["rules", "get", "generators", "preferences", "listClis", "defaultModel", "repositories", "suggestedRepositories"]);
const answer = (call: string, args: unknown[]): unknown => {
  const [first, second] = args as [never, never];
  switch (call) {
    case "models/listClis":
      return engine.second
        ? [...CLIS, { account: "codex", installed: true, models: [{ id: "second", name: "Second model", options: [] }] }]
        : CLIS;
    case "models/preferences":
      return { favorites: [], defaultModel: null, fallbackModel: engine.fallback };
    case "models/setFallback":
      return void (engine.fallback = first);
    case "projects/defaultModel":
      return engine.projectModel;
    case "projects/setDefaultModel":
      return void (engine.projectModel = (first as { model: object | null }).model);
    case "projects/repositories":
      return engine.repositories;
    case "projects/suggestedRepositories":
      return engine.suggested;
    case "projects/addRepository":
      engine.suggested = [];
      return (engine.repositories = [...engine.repositories, tracked(String(second).split("/").pop()!, false)]);
    case "projects/removeRepository":
      return (engine.repositories = engine.repositories.filter((each) => (each as { path: string }).path !== second));
    case "providers/list":
      return [
        { account: "claudeAgent", name: "Claude", email: "me@example.test", installed: true, signIn: "signed_in" },
        { account: "codex", name: "Codex", email: null, installed: engine.second !== null, signIn: "unknown", ...engine.second },
      ];
    case "textGeneration/get":
      return {
        model: { account: "claudeAgent", model: "opus" },
        choices: [
          { account: "claudeAgent", models: ["opus", "haiku"] },
          ...(engine.second ? [{ account: "codex", models: ["second"] }] : []),
        ],
      };
    case "textGeneration/rules":
      return engine.rules;
    case "textGeneration/changeRules":
      return (engine.rules = { ...engine.rules, ...(first as object) });
    case "textGeneration/generators":
      return engine.generators;
    case "textGeneration/saveGenerator":
      return (engine.generators = [...engine.generators, { ...OWN, ...(first as object), id: "gen-2", key: undefined }]);
    case "textGeneration/setGeneratorEnabled":
      return (engine.generators = [{ ...OWN, enabled: second }]);
    case "textGeneration/removeGenerator":
      return (engine.generators = []);
    case "textGeneration/testGenerator":
      return "tiny";
    case "reviewGuides/settings":
      return { enabled: true, model: null, instructions: "" };
    case "projectRules/get":
      return engine.project;
    case "projectRules/change": {
      const { set = {}, reset = [] } = second as { set?: { accounts?: object }; reset?: string[] };
      const own = [...new Set([...engine.project.own, ...Object.keys(set)])].filter((rule) => !reset.includes(rule));
      return (engine.project = {
        rules: { ...engine.project.rules, ...set, accounts: { ...(engine.project.rules.accounts as object), ...set.accounts } },
        own,
      });
    }
    case "secretSources/list":
      return { sources: engine.sources };
    default:
      return null;
  }
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const row = (id: string, path: string) => ({
  id,
  title: id,
  updated_at: "2026-01-01T00:00:00Z",
  created_at: "2026-01-01T00:00:00Z",
  workspace: { repo_provider: "local", repo_path: path },
});
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://api.example.test");
  if (pathname === "/local/engine/status") return json({ state: engine.state });
  if (pathname === "/agent/conversations") return json([row("one", "/work/alpha"), row("two", "/work/beta")]);
  const call = pathname.replace("/local/engine/v1/", "");
  if (call === pathname) return json({});
  // The chats of the engine do not matter here. An answer would start its reconnect timer.
  if (call.startsWith("threads/")) return new Promise<Response>(() => {});
  const { args = [] } = init?.body ? (JSON.parse(String(init.body)) as { args?: unknown[] }) : {};
  if (/^(textGeneration|projectRules|projects|models)/.test(call) && !READS.has(call.split("/")[1]!)) engine.calls.push([call, args]);
  const failure = engine.fail[call];
  return failure ? json(failure, 502) : json({ result: answer(call, args) ?? null });
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { ToastContainer } = await import("react-toastify");
const { msg, formatMsg } = await import("@/shared/lib/messages");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { MENU_GROUP_LABELS } = await import("@/features/local-runtime");
const { TextRulesSetting, GeneratorsSetting, ProjectRulesSection } = await import("../index");
const { ReviewGuidesSetting } = await import("@/features/review-guides");
after(() => dom.window.close());

const act = (run: () => void) =>
  React.act(async () => {
    run();
    await new Promise((done) => setTimeout(done, 40));
  });
const page = () => document.body.textContent ?? "";
const press = (target: Element, key: string) =>
  target.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
let unmount = async () => {};
async function mount(element: React.ReactNode) {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await act(() =>
    root.render(
      <TooltipProvider>
        {element}
        <ToastContainer />
      </TooltipProvider>,
    ),
  );
  await act(() => {});
  unmount = async () => {
    await act(() => root.unmount());
    container.remove();
  };
  return container;
}
afterEach(async () => {
  await unmount();
  Object.assign(engine, START, { calls: [], fail: {} });
});
/** The control with this accessible name. */
function named(name: string, tag = "input, textarea, button"): HTMLElement {
  const found = [...document.querySelectorAll<HTMLElement>(tag)].find(
    (each) =>
      each.getAttribute("aria-label") === name ||
      document.getElementById(each.getAttribute("aria-labelledby") ?? "")?.textContent === name ||
      document.querySelector(`label[for="${each.id}"]`)?.textContent === name ||
      each.textContent === name,
  );
  assert.ok(found, `${name}: ${page()}`);
  return found;
}
const click = (name: string) => act(() => named(name).click());
async function type(name: string, text: string, leave = true) {
  const field = named(name, "input, textarea") as HTMLInputElement;
  const proto = field.tagName === "TEXTAREA" ? dom.window.HTMLTextAreaElement : dom.window.HTMLInputElement;
  await act(() => {
    field.focus();
    Object.getOwnPropertyDescriptor(proto.prototype, "value")!.set!.call(field, text);
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  if (leave) await act(() => field.blur());
}
async function select(name: string, option: string) {
  const box = named(name, '[role="combobox"]');
  box.focus();
  await act(() => press(box, "Enter"));
  const item = [...document.querySelectorAll('[role="option"]')].find((each) => each.textContent === option);
  assert.ok(item, `${option}: ${page()}`);
  await act(() => press(item, "Enter"));
}

void test("the rules save title instructions, the style and the branch names", async () => {
  await mount(<TextRulesSetting />);
  await type(msg("text_rules.titles"), "  Short titles ");
  await select(msg("text_rules.style"), msg("text_rules.custom"));
  await type(msg("text_rules.style_instructions"), "Plain words");
  await click(msg("text_rules.templates"));
  await type(msg("text_rules.branch_prefix"), "team");
  await select(msg("text_rules.branches"), msg("text_rules.branch_semantic"));
  assert.equal(document.querySelector(`[aria-label="${msg("text_rules.branch_prefix")}"]`), null);
  assert.deepEqual(engine.calls, [
    ["textGeneration/changeRules", [{ titleInstructions: "Short titles" }]],
    ["textGeneration/changeRules", [{ commitStyle: { ...STYLE, mode: "custom" } }]],
    ["textGeneration/changeRules", [{ commitStyle: { ...STYLE, mode: "custom", instructions: "Plain words" } }]],
    [
      "textGeneration/changeRules",
      [{ commitStyle: { mode: "custom", instructions: "Plain words", useTemplates: false } }],
    ],
    ["textGeneration/changeRules", [{ branchPrefix: "team" }]],
    ["textGeneration/changeRules", [{ branchMode: "semantic" }]],
  ]);
});

void test("the commit model offers the user's model API, and Clear follows the common model again", async () => {
  await mount(<TextRulesSetting />);
  const trigger = () => named(msg("agent.model_menu.label"));
  assert.match(trigger().textContent ?? "", /Opus/);
  trigger().focus();
  await act(() => press(trigger(), "Enter"));
  const items = () => [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')];
  await act(() => document.querySelector<HTMLElement>('[role="menu"] button[aria-expanded="false"]')!.click());
  await click(msg(MENU_GROUP_LABELS.byok));
  const tiny = items().find((each) => each.textContent?.includes("Tiny"));
  assert.ok(tiny, page());
  await act(() => tiny.click());
  assert.deepEqual(engine.calls, [["textGeneration/changeRules", [{ commitModel: { account: "gen-1", model: "tiny" } }]]]);
  await click(`${msg("review_guides.reset")}: ${msg("text_rules.commit_model")}`);
  assert.deepEqual(engine.calls[1], ["textGeneration/changeRules", [{ commitModel: null }]]);
  assert.match(trigger().textContent ?? "", /Opus/);
});

void test("the review guides show the commit model while they have no model of their own", async () => {
  for (const [commitModel, shown] of [
    [null, /Opus/],
    [{ account: "claudeAgent", model: "haiku" }, /Haiku/],
  ] as const) {
    engine.rules = { ...RULES, commitModel };
    await mount(<ReviewGuidesSetting />);
    assert.match(named(msg("agent.model_menu.label")).textContent ?? "", shown);
    await unmount();
    unmount = async () => {};
  }
});

void test("the review guides offer only agents that can look through the folder", async () => {
  for (const readsFolder of [true, false]) {
    engine.second = { readsFolder };
    await mount(<ReviewGuidesSetting />);
    const trigger = named(msg("agent.model_menu.label"));
    trigger.focus();
    await act(() => press(trigger, "Enter"));
    for (const group of document.querySelectorAll<HTMLElement>('[role="menu"] button[aria-expanded="false"]'))
      await act(() => group.click());
    assert.match(page(), /Haiku/);
    assert.equal(page().includes("Second model"), readsFolder);
    await unmount();
    unmount = async () => {};
  }
});

void test("a refused rule goes back to the saved value, without a raw error", async () => {
  engine.fail["textGeneration/changeRules"] = { code: "internal", message: "raw error" };
  await mount(<TextRulesSetting />);
  await click(msg("text_rules.templates"));
  assert.equal(engine.calls.length, 1);
  assert.equal(named(msg("text_rules.templates")).getAttribute("aria-checked"), "true");
  assert.ok(page().includes(msg("settings.upkeep.save_failed")), page());
  assert.doesNotMatch(page(), /raw error/);
});

void test("a refused text stays in its field, and leaving the field saves it again", async () => {
  engine.fail["textGeneration/changeRules"] = { code: "internal", message: "raw error" };
  await mount(<TextRulesSetting />);
  const field = (label: string) => named(label, "input, textarea") as HTMLInputElement;
  for (const [label, text] of [
    [msg("text_rules.titles"), "Short titles"],
    [msg("text_rules.branch_prefix"), "team/"],
  ] as const) {
    await type(label, text);
    assert.equal(field(label).value, text);
  }
  engine.fail = {};
  await type(msg("text_rules.titles"), "Short titles");
  assert.deepEqual(engine.calls.at(-1), ["textGeneration/changeRules", [{ titleInstructions: "Short titles" }]]);
  assert.equal(field(msg("text_rules.titles")).value, "Short titles");
});

void test("rules that cannot be read show a failure, and Try again reads them", async () => {
  engine.fail["textGeneration/rules"] = { code: "internal", message: "raw error" };
  await mount(<TextRulesSetting />);
  assert.doesNotMatch(page(), /raw error/);
  engine.fail = {};
  await click(msg("settings.retry"));
  named(msg("text_rules.titles"), "textarea");
});

void test("Try again while the engine starts reads again by itself", async () => {
  engine.fail["textGeneration/rules"] = { code: "internal", message: "raw error" };
  await mount(<TextRulesSetting />);
  engine.fail["textGeneration/rules"] = { code: "disconnected", reason: "starting", message: "raw error" } as never;
  await click(msg("settings.retry"));
  engine.fail = {};
  await React.act(() => new Promise<void>((done) => setTimeout(done, 2_100)));
  named(msg("text_rules.titles"), "textarea");
});

void test("there are no rows while the engine is off", async () => {
  engine.state = "off";
  const container = await mount(
    <>
      <TextRulesSetting />
      <GeneratorsSetting />
      <ProjectRulesSection />
    </>,
  );
  assert.equal(container.textContent, "");
});

void test("a model API can be tested, switched off and removed after a question", async () => {
  const container = await mount(<GeneratorsSetting />);
  assert.ok(container.textContent?.includes(msg("text_generators.one_model")));
  await click(`${msg("text_generators.test")}: Home server`);
  assert.ok(page().includes(formatMsg("text_generators.test_passed", { model: "tiny" })), page());
  await click("Home server");
  assert.ok(container.textContent?.includes(msg("text_generators.off")));
  await click(`${msg("settings.keys.remove")}: Home server`);
  assert.equal(engine.calls.length, 2, "nothing goes before the answer");
  await click(msg("settings.keys.remove"));
  assert.deepEqual(engine.calls, [
    ["textGeneration/testGenerator", ["gen-1"]],
    ["textGeneration/setGeneratorEnabled", ["gen-1", false]],
    ["textGeneration/removeGenerator", ["gen-1"]],
  ]);
  assert.ok(container.textContent?.includes(msg("text_generators.empty")));
});

void test("the form checks the address and the key, and sends them once to the engine", async () => {
  engine.generators = [];
  await mount(<GeneratorsSetting />);
  await click(msg("text_generators.add"));
  await click(msg("connectors.local_mcp.add_button"));
  assert.ok(page().includes(msg("text_generators.key_missing")), page());
  await click(msg("text_generators.other"));
  await type(msg("settings.keys.field.endpoint"), "ftp://localhost");
  await click(msg("connectors.local_mcp.add_button"));
  assert.ok(page().includes(msg("text_generators.url_invalid")), page());
  assert.deepEqual(engine.calls, []);
  await type(msg("settings.keys.field.endpoint"), "http://localhost:9/v1");
  await type(msg("settings.keys.field.key"), "fake-key");
  engine.fail["textGeneration/saveGenerator"] = { code: "refused", message: "raw error" };
  await click(msg("connectors.local_mcp.add_button"));
  assert.ok(page().includes(msg("text_generators.refused")), page());
  assert.doesNotMatch(page(), /raw error/);
  engine.fail = {};
  await click(msg("connectors.local_mcp.add_button"));
  const input = { name: "", kind: "openaiCompatible", url: "http://localhost:9/v1", key: "fake-key" };
  assert.deepEqual(engine.calls, [
    ["textGeneration/saveGenerator", [input]],
    ["textGeneration/saveGenerator", [input]],
  ]);
  assert.equal(document.querySelector('[role="dialog"][data-state="open"]'), null);
  assert.ok(page().includes("localhost:9"));
});

void test("the key can stay in a secret source, and then the engine gets only its place", async () => {
  engine.generators = [];
  engine.sources = [{ id: "s1", name: "Work", account: "team.test", uses: [] }];
  await mount(<GeneratorsSetting />);
  await click(msg("text_generators.add"));
  await click(msg("text_generators.other"));
  await type(msg("settings.keys.field.endpoint"), "http://localhost:9/v1");
  await click(msg("secret_sources.from_source"));
  await type(msg("secret_sources.reference"), "op://vault/model/key");
  await click(msg("connectors.local_mcp.add_button"));
  assert.deepEqual(engine.calls, [
    [
      "textGeneration/saveGenerator",
      [
        {
          name: "",
          kind: "openaiCompatible",
          url: "http://localhost:9/v1",
          key: { provider: "s1", reference: "op://vault/model/key" },
        },
      ],
    ],
  ]);
});

void test("a new address for a saved key says that the key does not go along", async () => {
  await mount(<GeneratorsSetting />);
  await click(`${msg("project_actions.edit")}: Home server`);
  assert.equal(page().includes(msg("text_generators.key_new_address")), false);
  await type(msg("settings.keys.field.endpoint"), "http://localhost:8/v1");
  assert.ok(page().includes(msg("text_generators.key_new_address")), page());
});

void test("a project replaces a rule, and goes back to the general one", async () => {
  await mount(<ProjectRulesSection />);
  const back = (key: Parameters<typeof msg>[0]) => `${msg("settings.worktrees.project.general")}: ${msg(key)}`;
  const has = (label: string) => document.querySelector(`button[aria-label="${label}"]`) !== null;
  assert.equal(has(back("organise_chats_settings.on_merge")), true);
  assert.equal(has(back("organise_chats_settings.keep_pr")), false);
  await click(msg("organise_chats_settings.keep_pr"));
  assert.equal(has(back("organise_chats_settings.keep_pr")), true);
  await click(back("organise_chats_settings.on_merge"));
  assert.equal(has(back("organise_chats_settings.on_merge")), false);
  await select(msg("project_rules.title"), "beta");
  await click(msg("organise_chats_settings.auto_done"));
  assert.deepEqual(engine.calls, [
    ["projectRules/change", ["/work/alpha", { set: { keepWithPullRequest: false } }]],
    ["projectRules/change", ["/work/alpha", { reset: ["doneOnMerge"] }]],
    ["projectRules/change", ["/work/beta", { set: { doneAfterDays: null } }]],
  ]);
});

void test("automatic pull and agent credits change for all projects, and for one project", async () => {
  await mount(<TextRulesSetting />);
  await click(text("text_rules.auto_pull"));
  await click(text("text_rules.agent_credits"));
  await unmount();
  await mount(<ProjectRulesSection />);
  await click(text("text_rules.agent_credits"));
  await click(`${msg("settings.worktrees.project.general")}: ${text("text_rules.agent_credits")}`);
  assert.deepEqual(engine.calls, [
    ["textGeneration/changeRules", [{ autoPull: true }]],
    ["textGeneration/changeRules", [{ removeAgentCredits: true }]],
    ["projectRules/change", ["/work/alpha", { set: { removeAgentCredits: true } }]],
    ["projectRules/change", ["/work/alpha", { reset: ["removeAgentCredits"] }]],
  ]);
});

void test("a project continues its chats after a restart, and goes back to the general rule", async () => {
  await mount(<ProjectRulesSection />);
  await click(msg("settings.chat.continue"));
  assert.equal(named(msg("settings.chat.continue"), '[role="switch"]').getAttribute("aria-checked"), "true");
  await click(`${msg("settings.worktrees.project.general")}: ${msg("settings.chat.continue")}`);
  assert.deepEqual(engine.calls, [
    ["projectRules/change", ["/work/alpha", { set: { continueAfterRestart: true } }]],
    ["projectRules/change", ["/work/alpha", { reset: ["continueAfterRestart"] }]],
  ]);
});

void test("a project gets its own mode, account, streaming and worktree start", async () => {
  await mount(<ProjectRulesSection />);
  let told = 0;
  const tell = () => void (told += 1);
  window.addEventListener("skynet:project-rules-changed", tell);
  await modelsRead(text("chat_models.project"));
  await select(text("project_rules.mode"), msg("agent.mode.supervised.label"));
  assert.equal(document.querySelector('[aria-label="Codex"]'), null, "an account that is not installed has no row");
  await click("Claude");
  assert.equal(named("Claude", '[role="switch"]').getAttribute("aria-checked"), "false");
  await select(msg("settings.chat.streaming"), msg("settings.chat.streaming.turn"));
  await click(msg("agent.worktree.from_origin"));
  await select(msg("settings.worktrees.submodules"), msg("settings.worktrees.submodules.none"));
  await select(msg("settings.worktrees.submodules"), msg("settings.worktrees.submodules.project"));
  window.removeEventListener("skynet:project-rules-changed", tell);
  assert.deepEqual(
    engine.calls,
    [
      { permissionMode: "approval-required" },
      { accounts: { claudeAgent: false } },
      { responseStreaming: "turn" },
      { startFromRemote: true },
      { submodules: "none" },
      { submodules: null },
    ].map((set) => ["projectRules/change", ["/work/alpha", { set }]]),
  );
  assert.equal(told, 6, "the open chats read the rules again");
});

void test("a clean-up of a project that can delete asks first, also when the general rules come back", async () => {
  await mount(<ProjectRulesSection />);
  const general = (engine.project.rules as typeof PROJECT.rules).worktreeCleanup;
  await click(msg("settings.cleanup.on_merge"));
  assert.deepEqual(engine.calls, [], "nothing goes before the answer");
  await click(msg("project_actions.cancel"));
  assert.deepEqual(engine.calls, []);
  await click(msg("settings.cleanup.on_merge"));
  await click(msg("settings.cleanup.rule.confirm"));
  await click(msg("settings.cleanup.on_merge"));
  await click(`${msg("settings.worktrees.project.general")}: ${text("project_rules.cleanup")}`);
  assert.equal(engine.calls.length, 2);
  await click(msg("settings.cleanup.rule.confirm"));
  assert.deepEqual(engine.calls, [
    ["projectRules/change", ["/work/alpha", { set: { worktreeCleanup: { ...general, worktreeOnMerge: true } } }]],
    ["projectRules/change", ["/work/alpha", { set: { worktreeCleanup: general } }]],
    ["projectRules/change", ["/work/alpha", { reset: ["worktreeCleanup"] }]],
  ]);
});

/** Pick a model in the open row with this label. */
async function pickModel(label: string, model: string) {
  const row = named(label, '[role="switch"]').parentElement!;
  const trigger = row.querySelector<HTMLElement>(`[aria-label="${msg("agent.model_menu.label")}"]`);
  assert.ok(trigger, page());
  trigger.focus();
  await act(() => press(trigger, "Enter"));
  await act(() => document.querySelector<HTMLElement>('[role="menu"] button[aria-expanded="false"]')!.click());
  const item = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((each) => each.textContent?.includes(model));
  assert.ok(item, page());
  await act(() => item.click());
}

/** Wait for the models: a switch is disabled until there is a model to start with. */
async function modelsRead(label: string) {
  for (let turn = 0; turn < 50 && (named(label, '[role="switch"]') as HTMLButtonElement).disabled; turn++)
    await act(() => new Promise((done) => setTimeout(done, 5)));
}

void test("a fallback model for new chats is switched on, changed and switched off", async () => {
  await mount(<TextRulesSetting />);
  await modelsRead(text("chat_models.fallback"));
  await click(text("chat_models.fallback"));
  await pickModel(text("chat_models.fallback"), "Haiku");
  await click(text("chat_models.fallback"));
  assert.deepEqual(engine.calls, [
    ["models/setFallback", [{ account: "claudeAgent", model: "opus" }]],
    ["models/setFallback", [{ account: "claudeAgent", model: "haiku" }]],
    ["models/setFallback", [null]],
  ]);
});

void test("a project gets its own model for new chats, and a refused one goes back without a raw error", async () => {
  await mount(<ProjectRulesSection />);
  await modelsRead(text("chat_models.project"));
  await click(text("chat_models.project"));
  engine.fail["projects/setDefaultModel"] = { code: "failed", message: "raw engine text" };
  await click(text("chat_models.project"));
  assert.equal(named(text("chat_models.project"), '[role="switch"]').getAttribute("aria-checked"), "true");
  assert.doesNotMatch(page(), /raw engine text/);
  assert.deepEqual(engine.calls, [
    ["projects/setDefaultModel", [{ folder: "/work/alpha", model: { account: "claudeAgent", model: "opus" } }]],
    ["projects/setDefaultModel", [{ folder: "/work/alpha", model: null }]],
  ]);
});

void test("a project gets more repositories, and only an added one can be removed", async () => {
  engine.repositories = [tracked("inside", true)];
  engine.suggested = [{ name: "api", path: "/work/api" }];
  await mount(<ProjectRulesSection />);
  assert.match(page(), /inside/);
  await click("Add api");
  assert.equal(document.querySelector('button[aria-label="Remove inside from the project"]'), null);
  await click("Remove api from the project");
  assert.doesNotMatch(page(), /\/work\/api/);
  assert.deepEqual(engine.calls, [
    ["projects/addRepository", ["/work/alpha", "/work/api"]],
    ["projects/removeRepository", ["/work/alpha", "/work/api"]],
  ]);
});

void test("a repository from the folder button comes from the dialog that records the folder", async () => {
  window.skynetDesktop = { pickFolder: async () => "/work/new", pickPath: async () => "/not/recorded" };
  try {
    await mount(<ProjectRulesSection />);
    await click(msg("shared.path.choose_folder"));
    assert.deepEqual(engine.calls, [["projects/addRepository", ["/work/alpha", "/work/new"]]]);
  } finally {
    delete window.skynetDesktop;
  }
});

void test("a repository that the project refuses shows no raw error", async () => {
  engine.suggested = [{ name: "api", path: "/work/api" }];
  engine.fail["projects/addRepository"] = { code: "failed", message: "raw engine text" };
  await mount(<ProjectRulesSection />);
  await click("Add api");
  assert.match(page(), /Could not change the repositories/);
  assert.match(page(), /Could not change the repositories/);
  assert.doesNotMatch(page(), /raw engine text/);
  engine.fail["projects/addRepository"] = { code: "local.folder_not_picked", message: "raw engine text" };
  await click("Add api");
  assert.match(page(), /Pick this folder first/);
  assert.doesNotMatch(page(), /raw engine text/);
});
