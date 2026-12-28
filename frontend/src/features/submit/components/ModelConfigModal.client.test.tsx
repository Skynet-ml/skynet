/*
 * Mounts the model settings dialog in jsdom.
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

// A test swaps this to give the web account BYOK models.
let byokCatalog: { providers: string[]; models: CatalogModel[] } = { providers: [], models: [] };
const requested: string[] = [];
// A test sets this to hold the saved-keys request open.
let keysPending = false;
// A test sets this to give the server a model catalog; without it the load fails.
let serverCatalog: { providers: string[]; models: CatalogModel[] } | null = null;
// A test sets this to answer the key-model request in its own way.
let byokModelsReply: (() => Promise<Response>) | null = null;
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  requested.push(url);
  if (keysPending && url.endsWith("/billing/byok/keys")) return new Promise<Response>(() => {});
  if (url.endsWith("/billing/byok/models")) {
    if (byokModelsReply) return byokModelsReply();
    return new Response(JSON.stringify(byokCatalog), { status: 200 });
  }
  if (serverCatalog && url.endsWith("/models")) return Response.json(serverCatalog);
  return new Response("{}", { status: 404 });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { ByokKeysProvider } = await import("@/features/billing");
const { SettingsModalProvider } = await import("@/features/settings");
const { ModelConfigModal } = await import("./ModelConfigModal");
const { invalidateByokModelCatalog } = await import("@/shared/lib/model-catalog");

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
  initialKeys: React.ComponentProps<typeof ByokKeysProvider>["initialKeys"] = [],
  session: React.ComponentProps<typeof SessionProvider>["session"] = null,
) {
  const saved: ModelConfig[] = [];
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <SessionProvider session={session}>
        <SettingsModalProvider>
          <ByokKeysProvider initialKeys={initialKeys}>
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

const HOSTED_IDENTITY_KEY = "skynet.local.hosted-identity";

// First in the file: a later test fills the web key catalog's cache for the session.
for (const remote of [false, true]) {
  void test(`an empty ${remote ? "Remote" : "Mac"} picker says that the models load, then that they did not load`, async () => {
    let fail = () => {};
    byokModelsReply = () =>
      new Promise((resolve) => {
        fail = () => resolve(new Response("{}", { status: 500 }));
      });
    setLocal(true);
    invalidateByokModelCatalog();
    localStorage.setItem(HOSTED_IDENTITY_KEY, JSON.stringify({ name: "Test", email: null }));
    const m = await mount({ name: "", token_source: "byok" } as ModelConfig, {
      remote,
      catalogModels: [],
    });
    try {
      await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
      const text = () => document.body.textContent ?? "";
      assert.match(text(), /Loading the models/);
      assert.doesNotMatch(text(), /Could not load the models/);
      await React.act(async () => fail());
      await settle();
      assert.match(text(), /Could not load the models/);
      assert.doesNotMatch(text(), /Loading the models/);
    } finally {
      byokModelsReply = null;
      await m.unmount();
      cleanRemoteByok();
    }
  });
}

// Before any test that loads the server's catalog, which stays for the session.
void test("a failed model load says so, still says so when the list closes, and each open tries again", async () => {
  setLocal(false);
  const m = await mount({ name: "", token_source: "managed" } as ModelConfig, {
    catalogModels: [],
  });
  const trigger = () => dialog().querySelector('button[aria-haspopup="listbox"]')!;
  const text = () => document.body.textContent ?? "";
  const loads = () => requested.filter((url) => url.endsWith("api.example.test/models")).length;
  try {
    await click(trigger());
    assert.match(text(), /Could not load the models/);
    const before = loads();
    await click(trigger());
    assert.equal(loads(), before, "a closed list does not ask again");
    serverCatalog = { providers: [], models: CATALOG };
    await click(trigger());
    assert.equal(loads(), before + 1);
    assert.doesNotMatch(text(), /Could not load the models/);
    assert.match(text(), /Claude Opus 4\.5/);
  } finally {
    serverCatalog = null;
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

void test("in the Mac app, a saved managed model opens empty and lists no Skynet credits", async () => {
  setLocal(true);
  const m = await mount({
    name: "openrouter/anthropic/claude-opus-4.5",
    token_source: "managed",
  } as ModelConfig);
  try {
    const save = buttonByText("Save")!;
    assert.ok(save.disabled, "Save waits for a model");
    await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
    assert.equal(document.querySelector('[role="group"][aria-label="Skynet credits"]'), null);
    assert.equal(
      [...document.querySelectorAll('[role="option"]')].some((o) =>
        o.textContent?.includes("Opus 4.5"),
      ),
      false,
    );
  } finally {
    await m.unmount();
  }
});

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

const KEY_MODEL = {
  value: "openrouter/openai/web-key-model",
  label: "Web Key Model",
  provider: "openai",
  supports_thinking: true,
  supports_vision: false,
  reasoning_efforts: ["low", "high"],
  available: true,
  byok_provider: "openrouter",
} as CatalogModel;

void test("a Remote user with no web key who picks a Skynet credits model sees no key hint", async () => {
  const m = await mountRemoteByok([]);
  try {
    await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
    const credit = [
      ...document.querySelectorAll('[role="group"][aria-label="Skynet credits"] [role="option"]'),
    ].find((o) => o.textContent?.includes("Model A"));
    assert.ok(credit, "the credits group lists Model A");
    await click(credit);
    assert.doesNotMatch(
      dialog().textContent ?? "",
      /Your web account has no verified provider key/,
    );
  } finally {
    await m.unmount();
    cleanRemoteByok();
  }
});

void test("the picker lists Skynet credits and My keys, and a pick sets the billing source", async () => {
  const m = await mountRemoteByok([KEY_MODEL]);
  try {
    await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
    const groups = [...document.querySelectorAll('[role="group"]')].map((g) =>
      g.getAttribute("aria-label"),
    );
    assert.deepEqual(groups, ["Skynet credits", "My keys"]);
    const credit = [
      ...document.querySelectorAll('[role="group"][aria-label="Skynet credits"] [role="option"]'),
    ].find((o) => o.textContent?.includes("Model A"));
    assert.ok(credit, "the credits group lists Model A");
    await click(credit);
    await click(buttonByText("Save")!);
    assert.equal(m.saved.length, 1);
    assert.equal(m.saved[0]!.name, "openai/model-a");
    assert.equal(m.saved[0]!.token_source, "managed");
    assert.equal(m.saved[0]!.byok_provider, undefined);
  } finally {
    await m.unmount();
    cleanRemoteByok();
  }
});

void test("a None label adds a first row that saves no model", async () => {
  setLocal(false);
  const none = "None: my code calls no model";
  const m = await mount(
    { name: "openai/model-a", token_source: "byok", byok_provider: "openrouter" } as ModelConfig,
    { remote: true, catalogModels: HOSTED, noneLabel: none },
  );
  try {
    await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
    const first = document.querySelector('[role="option"]');
    assert.equal(first?.textContent?.trim(), none);
    await click(first!);
    assert.match(
      dialog().querySelector('button[aria-haspopup="listbox"]')?.textContent ?? "",
      /None: my code calls no model/,
    );
    assert.doesNotMatch(
      dialog().textContent ?? "",
      /bills tokens to your key/,
      "None keeps no billing source",
    );
    const save = buttonByText("Save")!;
    assert.equal(save.disabled, false, "None is a valid pick");
    await click(save);
    assert.equal(m.saved.length, 1);
    assert.equal(m.saved[0]!.name, "");
    assert.equal(m.saved[0]!.token_source, "managed");
    assert.equal(m.saved[0]!.byok_provider, undefined);
  } finally {
    await m.unmount();
  }
});

void test("with no None label the picker has no None row and Save waits for a model", async () => {
  setLocal(false);
  const m = await mount({ name: "", token_source: "managed" } as ModelConfig, {
    remote: true,
    catalogModels: HOSTED,
  });
  try {
    assert.ok(buttonByText("Save")!.disabled);
    await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
    assert.equal(
      [...document.querySelectorAll('[role="option"]')].some((o) =>
        o.textContent?.startsWith("None"),
      ),
      false,
    );
  } finally {
    await m.unmount();
  }
});

const VERIFIED_KEY = {
  id: "key-1",
  provider: "openrouter",
  last4: "abcd",
  status: "verified",
  addedAt: "2026-01-01T00:00:00Z",
} as const;

for (const local of [false, true]) {
  void test(`${local ? "in the Mac app" : "on the web"}, a My keys pick saves the key's billing source`, async () => {
    setLocal(local);
    byokCatalog = { providers: ["openrouter"], models: [KEY_MODEL] };
    invalidateByokModelCatalog();
    const m = await mount({ name: "", token_source: "managed" } as ModelConfig, {}, [VERIFIED_KEY]);
    try {
      await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
      const row = [
        ...document.querySelectorAll('[role="group"][aria-label="My keys"] [role="option"]'),
      ].find((o) => o.textContent?.includes("Web Key Model"));
      assert.ok(row, "the My keys group lists the key's model");
      await click(row);
      await click(buttonByText("Save")!);
      assert.equal(m.saved.length, 1);
      assert.equal(m.saved[0]!.name, "openrouter/openai/web-key-model");
      assert.equal(m.saved[0]!.token_source, "byok");
      assert.equal(m.saved[0]!.byok_provider, "openrouter");
    } finally {
      await m.unmount();
      byokCatalog = { providers: [], models: [] };
      invalidateByokModelCatalog();
    }
  });
}

void test("a model in both groups is selected only in its billing source, and the other row switches it", async () => {
  setLocal(true);
  localStorage.setItem(HOSTED_IDENTITY_KEY, JSON.stringify({ name: "Test", email: null }));
  byokCatalog = {
    providers: ["openrouter"],
    models: [{ ...HOSTED[0]!, byok_provider: "openrouter" } as CatalogModel],
  };
  const m = await mount(
    { name: "openai/model-a", token_source: "byok", byok_provider: "openrouter" } as ModelConfig,
    { remote: true, catalogModels: HOSTED },
  );
  try {
    await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
    const rowIn = (group: string) =>
      [...document.querySelectorAll(`[role="group"][aria-label="${group}"] [role="option"]`)].find(
        (o) => o.textContent?.includes("Model A"),
      )!;
    assert.equal(rowIn("My keys").getAttribute("aria-selected"), "true");
    assert.equal(rowIn("Skynet credits").getAttribute("aria-selected"), "false");
    await click(rowIn("Skynet credits"));
    await click(buttonByText("Save")!);
    assert.equal(m.saved.length, 1);
    assert.equal(m.saved[0]!.name, "openai/model-a");
    assert.equal(m.saved[0]!.token_source, "managed");
    assert.equal(m.saved[0]!.byok_provider, undefined);
  } finally {
    await m.unmount();
    cleanRemoteByok();
  }
});

void test("in the Mac app with no saved key, the dialog shows the Manage keys button", async () => {
  setLocal(true);
  invalidateByokModelCatalog();
  const m = await mount({ name: "", token_source: "managed" } as ModelConfig);
  try {
    assert.ok(
      dialog().querySelector('button[aria-label="Manage keys"]'),
      "the user can reach the key settings",
    );
    assert.ok(
      dialog().textContent?.includes("Add a provider key to pick a model."),
      "the dialog tells the user to add a provider key",
    );
  } finally {
    await m.unmount();
    invalidateByokModelCatalog();
  }
});

const manageKeys = () => dialog().querySelector('button[aria-label="Manage keys"]');

void test("in the Mac app with a verified key that lists a model, the dialog shows no Manage keys button", async () => {
  setLocal(true);
  byokCatalog = { providers: ["openrouter"], models: [KEY_MODEL] };
  invalidateByokModelCatalog();
  const m = await mount({ name: "", token_source: "managed" } as ModelConfig, {}, [VERIFIED_KEY]);
  try {
    assert.ok(!manageKeys(), "the dialog shows no Manage keys button");
    assert.ok(
      !dialog().textContent?.includes("Add a provider key to pick a model."),
      "the dialog shows no add-a-key hint",
    );
  } finally {
    await m.unmount();
    byokCatalog = { providers: [], models: [] };
    invalidateByokModelCatalog();
  }
});

void test("in the Mac app, the dialog shows no Manage keys button while the saved keys load", async () => {
  setLocal(true);
  byokCatalog = { providers: ["openrouter"], models: [KEY_MODEL] };
  invalidateByokModelCatalog();
  keysPending = true;
  const m = await mount({ name: "", token_source: "managed" } as ModelConfig, {}, [], {
    user: { name: "Test" },
    expires: "2999-01-01T00:00:00.000Z",
  });
  try {
    assert.ok(
      requested.some((u) => u.endsWith("/billing/byok/models")),
      "the key-model list arrived first",
    );
    assert.ok(!manageKeys(), "the dialog shows no Manage keys button");
  } finally {
    await m.unmount();
    keysPending = false;
    byokCatalog = { providers: [], models: [] };
    invalidateByokModelCatalog();
  }
});

void test("a Remote dialog with no list from its parent shows the models that it loads itself", async () => {
  setLocal(true);
  localStorage.setItem(HOSTED_IDENTITY_KEY, JSON.stringify({ name: "Test", email: null }));
  serverCatalog = { providers: ["openai"], models: HOSTED };
  const m = await mount({ name: "", token_source: "managed" } as ModelConfig, {
    remote: true,
    catalogModels: undefined,
  });
  try {
    await click(dialog().querySelector('button[aria-haspopup="listbox"]')!);
    assert.ok(
      [...document.querySelectorAll('[role="option"]')].some((o) =>
        o.textContent?.includes("Model B"),
      ),
      "the picker lists Model B",
    );
  } finally {
    await m.unmount();
    serverCatalog = null;
    cleanRemoteByok();
  }
});
