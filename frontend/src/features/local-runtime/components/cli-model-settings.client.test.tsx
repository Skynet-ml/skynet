/*
 * Mounts the model settings of one CLI in jsdom on a fake backend.
 * cli-model-settings.render.test.ts spawns it through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { CliListChange } from "@/shared/lib/api";
import type { HostCliProvider } from "../lib/add-provider";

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
  DocumentFragment: dom.window.DocumentFragment,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  customElements: dom.window.customElements,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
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
dom.window.matchMedia = matchMedia;
Object.assign(globalThis, { matchMedia });
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");
dom.window.__APP_ENV__ = { apiUrl: "http://api.test", appVersion: "0", localMode: true };
Object.assign(globalThis, { BroadcastChannel: undefined });


const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { msg } = await import("@/shared/lib/messages");
const { PROVIDERS_CHANGED_EVENT } = await import("../lib/add-provider");
const { CliModelSettings } = await import("./CliModelSettings");
const { act } = React;

after(() => dom.window.close());

type Lists = Record<string, string[]>;
/** Each test uses its own CLI, because the page keeps the choices of a CLI. */
const saved: Record<string, Lists> = {};
const listed: Record<string, string[]> = {};
const requests: string[] = [];
let refuse = false;
let listFails = false;
/** Holds back the next answer with the choices of one CLI until the test calls it. */
let held: { cli: string; answer?: () => void } | null = null;
let engineOn = false;
let starting = false;
let standard: { account: string; model: string } | null = null;

globalThis.fetch = async (input, init) => {
  const path = decodeURIComponent(String(input).replace("http://api.test", ""));
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  requests.push(path);
  if (path === "/local/engine/status") return json({ state: starting ? "starting" : engineOn ? "ready" : "off" });
  if (engineOn && path.endsWith("/models/preferences")) return json({ result: { favorites: [], defaultModel: standard } });
  if (engineOn && path.endsWith("/models/setDefault")) {
    if (refuse) return json({ detail: "refused" }, 500);
    standard = (JSON.parse(String(init?.body)) as { args: Array<typeof standard> }).args[0] ?? null;
    return json({ result: null });
  }
  if (engineOn && path.endsWith("/providers/list")) return json({ result: [] });
  if (engineOn && path.endsWith("/models/listClis"))
    return json({
      result: [{ account: "codex", installed: true, models: ["x", "y"].map((id) => ({ id, name: id, options: [] })) }],
    });
  if (path.startsWith("/local/host-cli/models")) {
    if (listFails) return json({ detail: "refused" }, 500);
    const models = Object.entries(listed).flatMap(([cli, ids]) =>
      ids.map((model) => ({ value: `${cli}/${model}`, label: model.toUpperCase() })),
    );
    return json({ models, signed_out: [], failed: [] });
  }
  const cli = Object.keys(saved).find((id) => path.includes(id));
  if (!cli) return json({ detail: "not here" }, 404);
  if (init?.body) {
    if (refuse) return json({ detail: "refused" }, 500);
    const { values } = JSON.parse(String(init.body)) as { values: Record<string, CliListChange | string[]> };
    for (const [key, change] of Object.entries(values)) {
      const rows = saved[cli]![key] ?? [];
      saved[cli]![key] = Array.isArray(change)
        ? change
        : [...new Set([...rows.filter((row) => !change.remove.includes(row)), ...change.add])];
    }
  }
  const fields = Object.entries(saved[cli]!).map(([key, value]) => ({
    key,
    kind: "models",
    group: "models",
    value,
  }));
  const hold = init?.body || held?.cli !== cli ? null : held;
  if (hold) {
    held = null;
    await new Promise<void>((resolve) => (hold.answer = resolve));
  }
  return json({ provider_id: cli, program: null, found_program: null, env: [], fields });
};

const flush = () =>
  act(async () => {
    for (let i = 0; i < 30; i++) await new Promise((resolve) => setImmediate(resolve));
  });

async function open(cli: string, models: string[], choices: Lists = { customModels: [] }) {
  listed[cli] = models;
  saved[cli] = { favoriteModels: [], hiddenModels: [], modelOrder: [], ...choices };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await act(async () =>
    root.render(
      <TooltipProvider>
        <CliModelSettings provider={{ id: cli, name: cli } as HostCliProvider} />
      </TooltipProvider>,
    ),
  );
  await click(container.querySelector("button")!);
  return {
    container,
    names: () => [...container.querySelectorAll("li bdi")].map((name) => name.textContent),
    close: () => act(async () => root.unmount()),
  };
}

async function click(button: HTMLElement) {
  await act(async () => button.click());
  await flush();
}

async function type(input: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

void test("a change keeps the choices that another window saved after this page loaded", async () => {
  const view = await open("cli-two-windows", ["a", "b", "c"], { customModels: ["mine"], favoriteModels: ["a"] });
  const now = saved["cli-two-windows"]!;
  try {
    now.favoriteModels = ["a", "b"];
    now.hiddenModels = ["b"];
    now.customModels = ["mine", "other"];
    const row = (name: string) =>
      [...view.container.querySelectorAll("li")].find((each) => each.querySelector("bdi")?.textContent === name)!;
    await click(row("C").querySelector<HTMLElement>("[aria-pressed]")!);
    await click(row("A").querySelector<HTMLElement>("[aria-pressed]")!);
    await click(row("C").querySelector<HTMLElement>("[role=switch]")!);
    await click([...row("mine").querySelectorAll("button")].at(-1)!);
    assert.deepEqual(now, {
      favoriteModels: ["b", "c"],
      hiddenModels: ["b", "c"],
      modelOrder: [],
      customModels: ["other"],
    });
  } finally {
    await view.close();
  }
});

void test("a favorite goes first, a move changes the order, and a hidden model stays in the list", async () => {
  const view = await open("cli-one", ["a", "b", "c"]);
  try {
    assert.deepEqual(view.names(), ["A", "B", "C"]);
    const stars = () => [...view.container.querySelectorAll<HTMLElement>("li [aria-pressed]")];
    await click(stars()[2]!);
    assert.deepEqual(view.names(), ["C", "A", "B"]);
    assert.deepEqual(saved["cli-one"]!.favoriteModels, ["c"]);
    // The buttons of the last row: favorite, up, down.
    const last = view.container.querySelectorAll("li")[2]!;
    const [, up, down] = [...last.querySelectorAll<HTMLButtonElement>("button")];
    assert.equal(down!.disabled, true);
    await click(up!);
    assert.deepEqual(view.names(), ["C", "B", "A"]);
    assert.deepEqual(saved["cli-one"]!.modelOrder, ["c", "b", "a"]);
    await click(view.container.querySelectorAll<HTMLElement>('[role="switch"]')[1]!);
    assert.deepEqual(saved["cli-one"]!.hiddenModels, ["b"]);
    assert.deepEqual(view.names(), ["C", "B", "A"]);
  } finally {
    await view.close();
  }
});

void test("a typed model id is checked, saved, listed and removed, and the chat menu loads again", async () => {
  let changed = 0;
  const count = () => changed++;
  window.addEventListener(PROVIDERS_CHANGED_EVENT, count);
  const view = await open("acp:two", ["a", "opus", "opus[1m]"]);
  try {
    assert.deepEqual(view.names(), ["A", "OPUS"]);
    const form = view.container.querySelector("form")!;
    const add = async (model: string) => {
      await type(form.querySelector("input")!, model);
      await click(form.querySelector<HTMLElement>('[type="submit"]')!);
    };
    await add("a");
    assert.ok(form.querySelector('[role="alert"]'));
    assert.deepEqual(saved["acp:two"]!.customModels, []);
    await add(" vendor/new ");
    assert.equal(form.querySelector('[role="alert"]'), null);
    assert.deepEqual(saved["acp:two"]!.customModels, ["vendor/new"]);
    assert.deepEqual(view.names(), ["A", "OPUS", "vendor/new"]);
    assert.equal(changed, 1);
    const row = view.container.querySelectorAll("li")[2]!;
    assert.equal(row.querySelector('[role="switch"]'), null);
    await click([...row.querySelectorAll("button")].at(-1)!);
    assert.deepEqual(saved["acp:two"]!.customModels, []);
    assert.deepEqual(view.names(), ["A", "OPUS"]);
    assert.equal(changed, 2);
  } finally {
    window.removeEventListener(PROVIDERS_CHANGED_EVENT, count);
    await view.close();
  }
});

void test("a refused change goes back", async () => {
  const view = await open("cli-three", ["a", "b"]);
  try {
    refuse = true;
    await click(view.container.querySelectorAll<HTMLElement>("li [aria-pressed]")[1]!);
    assert.deepEqual(view.names(), ["A", "B"]);
  } finally {
    refuse = false;
    await view.close();
  }
});

void test("Antigravity takes no typed id, and its settings do not start its own model listing", async () => {
  requests.length = 0;
  const view = await open("antigravity", ["a"], {});
  try {
    assert.deepEqual(view.names(), ["A"]);
    assert.equal(view.container.querySelector("form"), null);
    assert.ok(requests.includes("/local/host-cli/models"));
    assert.ok(!requests.some((path) => path.includes("provider=")));
  } finally {
    await view.close();
  }
});

void test("a long list has a filter and folds", async () => {
  const view = await open(
    "cli-four",
    Array.from({ length: 30 }, (_, index) => `model-${index}`),
  );
  try {
    assert.equal(view.names().length, 20);
    await type(view.container.querySelector("input")!, "model-29");
    assert.deepEqual(view.names(), ["MODEL-29"]);
  } finally {
    await view.close();
  }
});

void test("the open list gets the engine's models when the engine is ready, and keeps the typed text", async () => {
  starting = true;
  const view = await open("codex-cli", ["x"]);
  try {
    assert.equal(view.names().length, 1);
    await type(view.container.querySelector("form input")!, "half");
    starting = false;
    engineOn = true;
    // The page asks a starting engine again after two seconds.
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 2_300)));
    await flush();
    assert.equal(view.names().length, 2);
    assert.equal(view.container.querySelector<HTMLInputElement>("form input")!.value, "half");
  } finally {
    starting = false;
    engineOn = false;
    await view.close();
  }
});

const changed = async () => {
  await act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await flush();
};

void test("a failed reload shows the error above the old list, and Retry loads the list again", async () => {
  const view = await open("cli-five", ["a"]);
  const retry = () => [...view.container.querySelectorAll("button")].find((b) => b.textContent === msg("local_providers.retry"));
  try {
    await type(view.container.querySelector("form input")!, "half");
    listFails = true;
    await changed();
    assert.deepEqual(view.names(), ["A"]);
    assert.ok(retry());
    listFails = false;
    listed["cli-five"] = ["a", "b"];
    await click(retry()!);
    assert.equal(retry(), undefined);
    assert.deepEqual(view.names(), ["A", "B"]);
    assert.equal(view.container.querySelector<HTMLInputElement>("form input")!.value, "half");
  } finally {
    listFails = false;
    await view.close();
  }
});

void test("a change after the engine is ready keeps the engine's favorites", async () => {
  const view = await open("cli-six", ["a", "b", "c"]);
  const stars = () => [...view.container.querySelectorAll<HTMLElement>("li [aria-pressed]")];
  try {
    // The engine has its own list, and the settings file had none.
    saved["cli-six"]!.favoriteModels = ["c"];
    await changed();
    assert.deepEqual(view.names(), ["C", "A", "B"]);
    await click(stars()[1]!);
    assert.deepEqual([...saved["cli-six"]!.favoriteModels!].sort(), ["a", "c"]);
  } finally {
    await view.close();
  }
});

void test("choices that failed to load again load at the next news of the engine", async () => {
  const view = await open("cli-nine", ["a", "b"]);
  // The open list loads its choices itself. The chat menu does not.
  await view.close();
  const mine = saved["cli-nine"]!;
  delete saved["cli-nine"];
  await changed();
  saved["cli-nine"] = mine;
  const before = requests.length;
  await changed();
  assert.ok(requests.slice(before).some((path) => path.includes("cli-nine")));
});

void test("a read from before a change does not undo it", async () => {
  const view = await open("cli-seven", ["a", "b"]);
  const late: { cli: string; answer?: () => void } = { cli: "cli-seven" };
  try {
    held = late;
    await changed();
    await click(view.container.querySelectorAll<HTMLElement>("li [aria-pressed]")[1]!);
    assert.deepEqual(view.names(), ["B", "A"]);
    late.answer!();
    await flush();
    assert.deepEqual(view.names(), ["B", "A"]);
  } finally {
    held = null;
    await view.close();
  }
});

void test("the default model of new chats is set, moved and cleared, and a refusal changes nothing", async () => {
  engineOn = true;
  const view = await open("codex-cli", ["x", "y"]);
  try {
    // The buttons of a row: favorite, default, up, down.
    const row = (index: number) => view.container.querySelectorAll("li")[index]!;
    const button = (index: number) => row(index).querySelectorAll<HTMLButtonElement>("button")[1]!;
    const note = msg("cli_models.settings.is_default");
    const noted = () => [0, 1].map((index) => row(index).textContent!.includes(note));
    assert.deepEqual(noted(), [false, false]);
    await click(button(1));
    assert.deepEqual(standard, { account: "codex", model: "y" });
    assert.deepEqual(noted(), [false, true]);
    assert.equal(button(1).getAttribute("aria-pressed"), "true");
    await click(button(0));
    assert.deepEqual(noted(), [true, false]);
    refuse = true;
    await click(button(0));
    assert.deepEqual(noted(), [true, false]);
    refuse = false;
    await click(button(0));
    assert.equal(standard, null);
    assert.deepEqual(noted(), [false, false]);
  } finally {
    refuse = false;
    engineOn = false;
    await view.close();
  }
});
