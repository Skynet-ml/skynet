/*
 * Mounts the model settings dialog in jsdom with a local CLI status.
 * ModelConfigModal.render.test.ts spawns it through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { CatalogModel, ModelConfig } from "@/shared/types/api";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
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
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  NodeFilter: dom.window.NodeFilter,
  customElements: dom.window.customElements,
  matchMedia,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  // next-auth opens a Node BroadcastChannel that keeps the process alive; without one it uses a no-op.
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");

const FULL = ["low", "medium", "high", "xhigh", "max"];
const cliBase = {
  path: "/usr/local/bin/cli",
  version: "9.9.9",
  min_version: "1.0.0",
  version_ok: true,
  logged_in: true,
  login_hint: null,
  rate_limited_until: null,
};
// The levels come from the backend's CLI table, as `/local/status` sends them.
const STATUS = {
  local_mode: true,
  version: "0",
  docker: { available: true, error: null },
  sandbox_image: "x",
  clis: [
    {
      ...cliBase,
      id: "claude",
      models: ["anthropic/claude-opus-4.5"],
      efforts: { "anthropic/claude-opus-4.5": ["low", "medium", "high"] },
    },
    {
      ...cliBase,
      id: "codex",
      models: ["openai/gpt-6.1-sol"],
      efforts: { "openai/gpt-6.1-sol": FULL },
    },
  ],
};
// A test swaps these to sign the CLIs out or to give the web account BYOK models.
let status: typeof STATUS = STATUS;
let byokCatalog: { providers: string[]; models: CatalogModel[] } = { providers: [], models: [] };
const requested: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  requested.push(url);
  if (url.endsWith("/local/status")) return new Response(JSON.stringify(status), { status: 200 });
  if (url.endsWith("/billing/byok/models")) {
    return new Response(JSON.stringify(byokCatalog), { status: 200 });
  }
  return new Response("{}", { status: 404 });
}) as typeof fetch;
// The app keeps `/local/status` for 15 seconds; moving the clock on makes the next dialog fetch again.
const realNow = Date.now;
let skew = 0;
Date.now = () => realNow() + skew;
const expireStatus = () => {
  skew += 60_000;
};

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { ByokKeysProvider } = await import("@/features/billing");
const { SettingsModalProvider } = await import("@/features/settings");
const { ModelConfigModal } = await import("./ModelConfigModal");

after(() => dom.window.close());

// The OpenRouter catalog lists more levels for Opus 4.5 than Claude Code takes.
const CATALOG = [
  {
    value: "openrouter/anthropic/claude-opus-4.5",
    label: "Claude Opus 4.5",
    provider: "anthropic",
    supports_thinking: true,
    supports_vision: true,
    reasoning_efforts: ["none", "low", "medium", "high", "xhigh", "max"],
    available: true,
  },
] as CatalogModel[];

function setLocal(local: boolean) {
  dom.window.__APP_ENV__ = {
    apiUrl: "https://api.example.test",
    appVersion: "1",
    ...(local ? { localMode: true as const } : {}),
  };
}

async function settle() {
  for (let i = 0; i < 5; i++) {
    await React.act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

async function mount(
  config: ModelConfig,
  props: Partial<React.ComponentProps<typeof ModelConfigModal>> = {},
) {
  const saved: ModelConfig[] = [];
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <SessionProvider session={null}>
        <SettingsModalProvider>
          <ByokKeysProvider>
            <TooltipProvider>
              <ModelConfigModal
                open
                onOpenChange={() => {}}
                config={config}
                onSave={(c) => saved.push(c)}
                catalogModels={CATALOG}
                {...props}
              />
            </TooltipProvider>
          </ByokKeysProvider>
        </SettingsModalProvider>
      </SessionProvider>,
    );
  });
  await settle();
  return {
    saved,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

const dialog = () => document.querySelector('[role="dialog"]')!;
const buttonByText = (text: string) =>
  [...dialog().querySelectorAll("button")].find((b) => b.textContent?.trim() === text);

async function click(el: Element) {
  await React.act(async () => {
    el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  });
  await settle();
}

void test("a Claude Code model gets the slider over the CLI's levels, with no reset, model line or switch", async () => {
  setLocal(true);
  const m = await mount({
    name: "anthropic/claude-opus-4.5",
    token_source: "subscription",
    cli_provider: "claude",
    extra: { reasoning_effort: "medium" },
  } as ModelConfig);
  try {
    const slider = dialog().querySelector('[role="slider"]')!;
    assert.ok(slider, "the slider shows");
    // Default plus Claude Code's three levels, not the catalog's six.
    assert.equal(slider.getAttribute("aria-valuemax"), "3");
    assert.match(slider.getAttribute("aria-valuetext") ?? "", /^Medium/);
    const box = slider.closest(".effort-charge")!;
    assert.deepEqual(
      [...box.querySelectorAll("button")].map((b) => b.getAttribute("aria-label")),
      [],
    );
    assert.equal(dialog().querySelector('[role="switch"]'), null);
  } finally {
    await m.unmount();
  }
});

// The backend runs Max and a retired level at the model's top level.
for (const stored of ["max", "ultracode"]) {
  void test(`a saved "${stored}" shows the CLI's top level and Save keeps that level`, async () => {
    setLocal(true);
    const m = await mount({
      name: "anthropic/claude-opus-4.5",
      token_source: "subscription",
      cli_provider: "claude",
      extra: { reasoning_effort: stored },
    } as ModelConfig);
    try {
      const slider = dialog().querySelector('[role="slider"]')!;
      assert.equal(slider.getAttribute("aria-valuenow"), "3");
      assert.match(slider.getAttribute("aria-valuetext") ?? "", /^High/);
      await click(buttonByText("Save")!);
      assert.equal(m.saved.length, 1);
      assert.equal(m.saved[0]!.extra?.reasoning_effort, "high");
    } finally {
      await m.unmount();
    }
  });
}

void test('a saved "none" the CLI does not take shows Default and Save clears it', async () => {
  setLocal(true);
  const m = await mount({
    name: "anthropic/claude-opus-4.5",
    token_source: "subscription",
    cli_provider: "claude",
    extra: { reasoning_effort: "none" },
  } as ModelConfig);
  try {
    const slider = dialog().querySelector('[role="slider"]')!;
    assert.equal(slider.getAttribute("aria-valuenow"), "0");
    assert.match(slider.getAttribute("aria-valuetext") ?? "", /^Default/);
    await click(buttonByText("Save")!);
    assert.equal(m.saved.length, 1);
    assert.equal(m.saved[0]!.extra?.reasoning_effort, undefined);
    assert.equal(m.saved[0]!.name, "anthropic/claude-opus-4.5");
  } finally {
    await m.unmount();
  }
});

void test("a Codex model gets its CLI levels and keeps a level it takes", async () => {
  setLocal(true);
  const m = await mount({
    name: "openai/gpt-6.1-sol",
    token_source: "subscription",
    cli_provider: "codex",
    extra: { reasoning_effort: "xhigh" },
  } as ModelConfig);
  try {
    const slider = dialog().querySelector('[role="slider"]')!;
    assert.equal(slider.getAttribute("aria-valuemax"), String(FULL.length));
    assert.equal(slider.getAttribute("aria-valuenow"), "4");
    await click(buttonByText("Save")!);
    assert.equal(m.saved[0]!.extra?.reasoning_effort, "xhigh");
  } finally {
    await m.unmount();
  }
});

void test("an OpenRouter model gets the composer slider over the catalog's levels", async () => {
  setLocal(false);
  const m = await mount({
    name: "openrouter/anthropic/claude-opus-4.5",
    token_source: "managed",
    extra: { reasoning_effort: "max" },
  } as ModelConfig);
  try {
    const slider = dialog().querySelector('[role="slider"]');
    assert.ok(slider, "the dialog uses the composer's slider");
    assert.match(slider.getAttribute("aria-valuetext") ?? "", /Max/);
    const segments = [...dialog().querySelectorAll('[role="radio"]')].filter((r) =>
      ["Low", "Medium", "High", "Extra high", "Max"].includes(r.textContent ?? ""),
    );
    assert.equal(segments.length, 0, "no effort segments remain");
    assert.ok(dialog().querySelector('[role="switch"]'), "the thinking switch stays");
    await click(buttonByText("Save")!);
    assert.equal(m.saved[0]!.extra?.reasoning_effort, "max");
  } finally {
    await m.unmount();
  }
});

// Hosted models for the remote picker, which lists `catalogModels` as given.
const HOSTED = [
  {
    value: "openai/model-a",
    label: "Model A",
    provider: "openai",
    supports_thinking: true,
    supports_vision: false,
    reasoning_efforts: ["low", "medium", "high"],
    available: true,
    takes_temperature: true,
    default_temperature: 0.3,
    max_output_tokens: 4000,
  },
  {
    value: "openai/model-b",
    label: "Model B",
    provider: "openai",
    supports_thinking: true,
    supports_vision: false,
    reasoning_efforts: ["low", "medium", "high"],
    available: true,
    takes_temperature: true,
    default_temperature: 0.7,
    max_output_tokens: 100000,
  },
  {
    value: "openai/no-temperature",
    label: "No Temperature",
    provider: "openai",
    supports_thinking: false,
    supports_vision: false,
    available: true,
    takes_temperature: false,
    max_output_tokens: 8000,
  },
] as CatalogModel[];

const field = (suffix: string) =>
  dialog().querySelector<HTMLInputElement>(`input[id$="-${suffix}"]`);

void test("picking another model starts its own temperature and max tokens and clears the thinking level", async () => {
  setLocal(false);
  const m = await mount(
    {
      name: "openai/model-a",
      token_source: "managed",
      temperature: 0.2,
      max_tokens: 1000,
      extra: { reasoning_effort: "high" },
    } as ModelConfig,
    { remote: true, catalogModels: HOSTED },
  );
  try {
    await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
    const row = [...document.querySelectorAll('[role="option"]')].find((o) =>
      o.textContent?.includes("Model B"),
    );
    assert.ok(row, "the picker lists Model B");
    await click(row);
    assert.equal(Number(field("temperature")?.value), 0.7);
    assert.equal(Number(field("max-tokens")?.value), 32768);
    await click(buttonByText("Save")!);
    assert.equal(m.saved.length, 1);
    assert.equal(m.saved[0]!.name, "openai/model-b");
    assert.equal(m.saved[0]!.temperature, 0.7);
    assert.equal(m.saved[0]!.max_tokens, 32768);
    assert.equal(m.saved[0]!.extra?.reasoning_effort, undefined);
  } finally {
    await m.unmount();
  }
});

void test("a model that takes no temperature hides the field and Save drops a stored temperature", async () => {
  setLocal(false);
  const m = await mount(
    {
      name: "openai/no-temperature",
      token_source: "managed",
      temperature: 0.5,
      max_tokens: 2000,
    } as ModelConfig,
    { remote: true, catalogModels: HOSTED },
  );
  try {
    assert.ok(field("max-tokens"), "the max tokens field shows");
    assert.equal(field("max-tokens")!.closest("[inert]"), null, "a chosen model is not inert");
    assert.equal(field("temperature"), null);
    await click(buttonByText("Save")!);
    assert.equal(m.saved.length, 1);
    assert.equal(m.saved[0]!.temperature, undefined);
    assert.equal(m.saved[0]!.max_tokens, 2000);
  } finally {
    await m.unmount();
  }
});

void test("with no model chosen the Parameters section is inert", async () => {
  setLocal(false);
  const m = await mount({ name: "", token_source: "managed" } as ModelConfig, {
    remote: true,
    catalogModels: HOSTED,
  });
  try {
    const wrapper = field("max-tokens")?.closest("[inert]");
    assert.ok(wrapper, "the parameters sit inside an inert wrapper");
  } finally {
    await m.unmount();
  }
});

const pickRow = async (text: string) => {
  await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
  const row = [...document.querySelectorAll('[role="option"]')].find((o) =>
    o.textContent?.includes(text),
  );
  assert.ok(row, `the picker lists ${text}`);
  await click(row);
};

void test("in the Mac app, picking a model sets its CLI and Save keeps it", async () => {
  setLocal(true);
  const m = await mount({
    name: "",
    token_source: "subscription",
    cli_provider: null,
  } as ModelConfig);
  try {
    await pickRow("gpt-6.1");
    await click(buttonByText("Save")!);
    assert.equal(m.saved.length, 1);
    assert.equal(m.saved[0]!.name, "openai/gpt-6.1-sol");
    assert.equal(m.saved[0]!.token_source, "subscription");
    assert.equal(m.saved[0]!.cli_provider, "codex");
  } finally {
    await m.unmount();
  }
});

void test("in the Mac app, a picked thinking CLI model shows the effort control with no Parameters fold", async () => {
  setLocal(true);
  const m = await mount({
    name: "",
    token_source: "subscription",
    cli_provider: null,
  } as ModelConfig);
  try {
    assert.equal(dialog().querySelector('[role="slider"]'), null, "no model, no effort control");
    await pickRow("gpt-6.1");
    const slider = dialog().querySelector('[role="slider"]');
    assert.ok(slider, "the effort control shows");
    assert.equal(slider.getAttribute("aria-valuemax"), String(FULL.length));
    assert.equal(buttonByText("Parameters"), undefined);
  } finally {
    await m.unmount();
  }
});

for (const saved of [
  {
    name: "openrouter/anthropic/claude-opus-4.5",
    token_source: "byok",
    byok_provider: "openrouter",
  },
  { name: "openrouter/anthropic/claude-opus-4.5", token_source: "managed" },
] as ModelConfig[]) {
  void test(`in the Mac app, a saved ${saved.token_source} model opens empty on the CLI plan with no source picker`, async () => {
    setLocal(true);
    const m = await mount(saved);
    try {
      assert.equal(dialog().querySelector('[data-tutorial="model-billing-source"]'), null);
      const save = buttonByText("Save")!;
      assert.ok(save.disabled, "Save waits for a model");
      await click(save);
      assert.equal(m.saved.length, 0);
      await pickRow("Opus 4.5");
      await click(buttonByText("Save")!);
      assert.equal(m.saved.length, 1);
      assert.equal(m.saved[0]!.name, "anthropic/claude-opus-4.5");
      assert.equal(m.saved[0]!.token_source, "subscription");
      assert.equal(m.saved[0]!.cli_provider, "claude");
      assert.equal(m.saved[0]!.byok_provider, undefined);
    } finally {
      await m.unmount();
    }
  });
}

void test("in the Mac app with no CLI signed in, the dialog says to sign in", async () => {
  setLocal(true);
  status = { ...STATUS, clis: STATUS.clis.map((c) => ({ ...c, logged_in: false })) };
  expireStatus();
  const m = await mount({
    name: "",
    token_source: "subscription",
    cli_provider: null,
  } as ModelConfig);
  try {
    assert.match(dialog().textContent ?? "", /No CLI is signed in on this computer/);
  } finally {
    await m.unmount();
    status = STATUS;
    expireStatus();
  }
});

const HOSTED_IDENTITY_KEY = "skynet.local.hosted-identity";

async function mountRemoteByok(models: CatalogModel[]) {
  setLocal(true);
  localStorage.setItem(HOSTED_IDENTITY_KEY, JSON.stringify({ name: "Test", email: null }));
  byokCatalog = { providers: ["openrouter"], models };
  requested.length = 0;
  return mount(
    {
      name: "",
      token_source: "byok",
      byok_provider: "openrouter",
    } as ModelConfig,
    { remote: true, catalogModels: HOSTED },
  );
}

function cleanRemoteByok() {
  localStorage.removeItem(HOSTED_IDENTITY_KEY);
  byokCatalog = { providers: [], models: [] };
}

void test("a Remote BYOK model list comes from the web account's catalog", async () => {
  const m = await mountRemoteByok([
    {
      value: "openrouter/openai/web-key-model",
      label: "Web Key Model",
      provider: "openai",
      supports_thinking: true,
      supports_vision: false,
      reasoning_efforts: ["low", "high"],
      available: true,
      byok_provider: "openrouter",
    } as CatalogModel,
  ]);
  try {
    assert.ok(
      requested.some((u) => u.endsWith("/local/hosted/billing/byok/models")),
      "the dialog asks the hosted BYOK catalog",
    );
    await pickRow("Web Key Model");
    await click(buttonByText("Save")!);
    assert.equal(m.saved.length, 1);
    assert.equal(m.saved[0]!.name, "openrouter/openai/web-key-model");
    assert.equal(m.saved[0]!.token_source, "byok");
  } finally {
    await m.unmount();
    cleanRemoteByok();
  }
});

void test("a Remote BYOK dialog with no web key says to add one on the web", async () => {
  const m = await mountRemoteByok([]);
  try {
    assert.match(dialog().textContent ?? "", /Your web account has no verified provider key/);
  } finally {
    await m.unmount();
    cleanRemoteByok();
  }
});
