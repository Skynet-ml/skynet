/*
 * Mounts the menu in jsdom. composer-model-menu.render.test.ts spawns it
 * through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test, type TestContext } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { MenuSide } from "@/features/local-runtime";
import type { CatalogModel } from "@/shared/types/api";
import type { ModelMenuAccounts, ModelMenuCliModels } from "./composer-model-menu";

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

const { createRoot } = await import("react-dom/client");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { setKeyRules } = await import("@/shared/lib/key-rules");

after(() => dom.window.close());

const LISTED: CatalogModel[] = [
  {
    value: "openrouter/openai/gpt-5.5",
    label: "GPT-5.5",
    display_name: "GPT-5.5",
    provider: "openai",
    supports_thinking: true,
    supports_vision: true,
    supports_fast: true,
    reasoning_efforts: ["low", "medium", "high"],
    available: true,
  },
  {
    value: "openrouter/openai/gpt-5.4-mini",
    label: "GPT-5.4 mini",
    display_name: "GPT-5.4 mini",
    provider: "openai",
    supports_thinking: true,
    supports_vision: true,
    reasoning_efforts: ["low", "medium", "high"],
    available: true,
  },
];

const WEB: CatalogModel[] = LISTED.map((model) => ({
  ...model,
  value: model.value.replace("openrouter/", ""),
  featured: true,
}));
const SEARCHABLE: CatalogModel = {
  ...WEB[0]!,
  value: "openrouter/anthropic/search-candidate",
  label: "Search candidate",
  display_name: "Search candidate",
  provider: "anthropic",
  featured: false,
};
const UNAVAILABLE: CatalogModel = {
  ...SEARCHABLE,
  value: "openrouter/anthropic/unavailable-candidate",
  label: "Unavailable candidate",
  display_name: "Unavailable candidate",
  available: false,
};
const WEB_ALL = [...WEB, SEARCHABLE, UNAVAILABLE];
globalThis.fetch = async (url) =>
  new Response(
    JSON.stringify(
      String(url).includes("/models/fast-mode")
        ? {
            supports_fast: /claude-opus-5\.5|gpt-5\.5/.test(String(url)),
            supports_ultrafast: /gpt-5\.5/.test(String(url)),
            fast_price_range: /claude-opus-5\.5|gpt-5\.5/.test(String(url)) ? [2, 2] : null,
            ultrafast_price_range: /gpt-5\.5/.test(String(url)) ? [3, 5.5] : ["3", 4],
          }
        : { providers: [], models: WEB_ALL },
    ),
    {
      headers: { "Content-Type": "application/json" },
    },
  );
const { ComposerModelMenu } = await import("./composer-model-menu");
const { msg } = await import("@/shared/lib/messages");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { saveCliModelPrefs } = await import("@/shared/lib/cli-model-prefs");
const { getModelFastMode } = await import("@/shared/lib/model-catalog");

interface Calls {
  model: Array<string | null>;
  effort: Array<string | null>;
  fast: boolean[];
  ultrafast: boolean[];
}

async function mount(
  effort: string | null = null,
  models: CatalogModel[] | null = LISTED,
  allModels?: CatalogModel[],
  side?: MenuSide,
  accounts?: ModelMenuAccounts,
  cliModels?: ModelMenuCliModels,
  start: string | null = (models ?? WEB)[0]!.value,
  keyModels?: CatalogModel[],
) {
  const calls: Calls = { model: [], effort: [], fast: [], ultrafast: [] };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  function ControlledMenu({ cliModels }: { cliModels?: ModelMenuCliModels }) {
    const [value, setValue] = React.useState<string | null>(start);
    const [level, setLevel] = React.useState(effort);
    const [fast, setFast] = React.useState(false);
    const [ultrafast, setUltrafast] = React.useState(false);
    return (
      <TooltipProvider>
        <ComposerModelMenu
          value={value}
          onChange={(m) => {
            calls.model.push(m);
            setValue(m);
          }}
          effort={level}
          onEffortChange={(e) => {
            calls.effort.push(e);
            setLevel(e);
          }}
          fast={fast}
          onFastChange={(on) => {
            calls.fast.push(on);
            setFast(on);
          }}
          ultrafast={ultrafast}
          onUltrafastChange={(on) => {
            calls.ultrafast.push(on);
            setUltrafast(on);
          }}
          models={models ?? undefined}
          allModels={allModels}
          keyModels={keyModels}
          side={side}
          accounts={accounts}
          cliModels={cliModels}
        />
      </TooltipProvider>
    );
  }
  await React.act(async () => {
    root.render(<ControlledMenu cliModels={cliModels} />);
  });
  const trigger = container.querySelector<HTMLButtonElement>("button")!;
  await React.act(async () => {
    if (!trigger.disabled) trigger.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  return {
    calls,
    trigger,
    setCliModels: (next: ModelMenuCliModels) =>
      React.act(async () => root.render(<ControlledMenu cliModels={next} />)),
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

function byLabel(label: string): HTMLButtonElement | null {
  return document.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
}

// Each row's text starts with the provider logo's title.
function menuRows(): string[] {
  return [...document.querySelectorAll('[role="menuitem"]')].map((el) =>
    (el.textContent ?? "").replace(/^OpenAI/, ""),
  );
}

async function click(el: Element) {
  await React.act(async () => {
    el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  });
}

void test("a listed model opens the slider first with a visible model selector", async () => {
  const m = await mount();
  try {
    const slider = document.querySelector('[role="slider"]')!;
    assert.ok(slider);
    assert.deepEqual(menuRows(), []);
    assert.equal((document.querySelector('[role="menu"]') as HTMLElement).style.zIndex, "50");
    const selector = byLabel("Choose a model: GPT-5.5")!;
    assert.equal(selector.getAttribute("aria-expanded"), "false");
    assert.ok(selector.querySelector("svg"));
    assert.equal(shownText(selector.querySelector("[dir=ltr]")!), "GPT-5.5");
    assert.ok(selector.compareDocumentPosition(slider) & Node.DOCUMENT_POSITION_FOLLOWING);
    // The level hint stays for screen readers only; no end labels show.
    const hint = document.getElementById(slider.getAttribute("aria-describedby")!)!;
    assert.equal(hint.className, "sr-only");
    assert.equal(hint.textContent, "The model's default level");
    assert.doesNotMatch(document.body.textContent ?? "", /Faster|Smarter/);
  } finally {
    await m.unmount();
  }
});

for (const models of [LISTED, null]) {
  void test(`model search filters ${models ? "local" : "web"} rows and supports keyboard selection`, async () => {
    const m = await mount(null, models);
    try {
      await click(byLabel("Choose a model: GPT-5.5")!);
      const input = document.querySelector<HTMLInputElement>('input[aria-label="Search models…"]')!;
      assert.equal(document.activeElement, input);
      const setSearch = async (value: string) => {
        await React.act(async () => {
          Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
          input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
        });
      };
      await setSearch("  MiNI  ");
      assert.deepEqual(menuRows(), ["GPT-5.4 mini"]);
      assert.equal(document.activeElement, input);
      await React.act(async () => {
        const result = document.querySelector('[role="menuitem"]')!;
        for (const type of ["pointermove", "pointerout"]) {
          const event = new dom.window.MouseEvent(type, { bubbles: true, relatedTarget: document.body });
          Object.defineProperty(event, "pointerType", { value: "mouse" });
          result.dispatchEvent(event);
        }
      });
      assert.equal(document.activeElement, input);
      await setSearch("missing model");
      assert.deepEqual(menuRows(), []);
      assert.match(document.querySelector('[role="status"]')?.textContent ?? "", /No matching models/);
      await setSearch("openai");
      assert.deepEqual(menuRows(), ["GPT-5.5", "GPT-5.4 mini"]);
      await setSearch("gpt-5.4-mini");
      assert.deepEqual(menuRows(), ["GPT-5.4 mini"]);
      await React.act(async () => {
        input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true, cancelable: true }));
      });
      const row = document.querySelector<HTMLElement>('[role="menuitem"]')!;
      assert.equal(document.activeElement, row);
      await React.act(async () => {
        row.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true, cancelable: true }));
      });
      assert.equal(document.activeElement, input);
      await React.act(async () => {
        input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true, cancelable: true }));
        row.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
      });
      assert.equal(m.calls.model.at(-1), (models ?? WEB)[1]!.value);
      assert.ok(document.querySelector('[role="slider"]'));
      await click(byLabel("Choose a model: GPT-5.4 mini")!);
      assert.equal(document.querySelector<HTMLInputElement>('input')?.value, "");
      assert.equal(menuRows().length, 2);
    } finally {
      await m.unmount();
    }
  });
}

for (const local of [false, true]) {
  void test(`${local ? "explicit engine" : "web"} search includes the full available catalog and restores the shortlist`, async () => {
    const m = await mount(null, local ? WEB : null, local ? WEB_ALL : undefined);
    try {
      await click(byLabel("Choose a model: GPT-5.5")!);
      const input = document.querySelector<HTMLInputElement>('input[aria-label="Search models…"]')!;
      const setSearch = async (value: string) => {
        await React.act(async () => {
          Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
          input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
        });
      };
      assert.deepEqual(menuRows(), ["GPT-5.5", "GPT-5.4 mini"]);
      await setSearch("candidate");
      assert.equal(document.querySelectorAll('[role="menuitem"]').length, 1);
      assert.match(document.querySelector('[role="menuitem"]')!.textContent!, /Search candidate/);
      await setSearch("unavailable");
      assert.deepEqual(menuRows(), []);
      await setSearch("   ");
      assert.deepEqual(menuRows(), ["GPT-5.5", "GPT-5.4 mini"]);
      await setSearch("anthropic");
      const row = document.querySelector('[role="menuitem"]')!;
      await click(row);
      assert.equal(m.calls.model.at(-1), SEARCHABLE.value);
      assert.ok(byLabel("Choose a model: Search candidate"));
      await click(byLabel("Choose a model: Search candidate")!);
      assert.equal(document.querySelector<HTMLInputElement>('input')?.value, "");
      assert.equal(document.querySelectorAll('[role="menuitem"]').length, 3);
      const reopened = document.querySelector<HTMLInputElement>('input')!;
      await React.act(async () => {
        Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(reopened, "candidate");
        reopened.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
      assert.equal(document.querySelectorAll('[role="menuitem"]').length, 1);
    } finally {
      await m.unmount();
    }
  });
}

void test("the Suggested and All tabs switch the list, and a search hides them", async () => {
  const m = await mount(null, null);
  try {
    await click(byLabel("Choose a model: GPT-5.5")!);
    const radio = (name: RegExp) =>
      [...document.querySelectorAll<HTMLButtonElement>('[role="radio"]')].find((b) => name.test(b.getAttribute("aria-label") ?? ""))!;
    assert.equal(radio(/Suggested/).getAttribute("aria-checked"), "true");
    assert.equal(radio(/All/).getAttribute("aria-label"), "All (3)");
    assert.equal(radio(/All/).textContent, "");
    assert.deepEqual(menuRows(), ["GPT-5.5", "GPT-5.4 mini"]);
    await click(radio(/All/));
    assert.equal(document.querySelectorAll('[role="menuitem"]').length, 3);
    // The list slides in from the side of the tab it belongs to; a fresh open does not slide.
    assert.equal(document.querySelector(".model-view")?.getAttribute("data-slide"), "all");
    await click(radio(/Suggested/));
    assert.deepEqual(menuRows(), ["GPT-5.5", "GPT-5.4 mini"]);
    const input = document.querySelector<HTMLInputElement>('input[aria-label="Search models…"]')!;
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, "candidate");
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    // A search covers every section, so the switch hides while it is typed.
    assert.equal(document.querySelector('[role="radiogroup"]'), null);
    assert.equal(menuRows().length, 1);
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, "");
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    assert.equal(radio(/Suggested/).getAttribute("aria-checked"), "true");
    assert.deepEqual(menuRows(), ["GPT-5.5", "GPT-5.4 mini"]);
  } finally {
    await m.unmount();
  }
});

void test("a list with no models outside the shortlist shows no tabs", async () => {
  const m = await mount();
  try {
    await click(byLabel("Choose a model: GPT-5.5")!);
    assert.equal(document.querySelector('[role="radiogroup"]'), null);
  } finally {
    await m.unmount();
  }
});

const TWO_LABS_LOCAL: CatalogModel[] = [
  ...LISTED,
  {
    ...LISTED[0]!,
    value: "openrouter/anthropic/claude-sonnet-5.5",
    label: "Claude Sonnet 5.5",
    display_name: "Claude Sonnet 5.5",
    provider: "anthropic",
  },
];

// SKY-653: a search that spans two providers keeps one headed section per provider.
for (const local of [false, true]) {
  void test(`${local ? "local" : "web"} search across two providers shows both provider headers`, async () => {
    const m = await mount(null, local ? TWO_LABS_LOCAL : null);
    try {
      await click(byLabel("Choose a model: GPT-5.5")!);
      const input = document.querySelector<HTMLInputElement>('input[aria-label="Search models…"]')!;
      await React.act(async () => {
        Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, local ? "5.5" : "e");
        input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
      const sections = [...document.querySelectorAll('[role="group"].model-section')].map((group) => [
        group.getAttribute("aria-label"),
        group.querySelectorAll('[role="menuitem"]').length,
      ]);
      assert.deepEqual(sections, local ? [["OpenAI", 1], ["Anthropic", 1]] : [["OpenAI", 2], ["Anthropic", 1]]);
    } finally {
      await m.unmount();
    }
  });
}

void test("the web catalog unfolds models above the slider and collapses after selection", async () => {
  const m = await mount("high", null);
  try {
    const slider = document.querySelector('[role="slider"]')!;
    assert.ok(slider);
    assert.equal(slider.getAttribute("aria-valuenow"), "3");
    assert.equal(byLabel("Fast mode"), null);
    await click(byLabel("Choose a model: GPT-5.5")!);
    const rows = [...document.querySelectorAll('[role="menuitem"]')];
    assert.deepEqual(menuRows(), ["GPT-5.5", "GPT-5.4 mini"]);
    assert.ok(rows[0]!.compareDocumentPosition(slider) & Node.DOCUMENT_POSITION_FOLLOWING);
    await click(rows[1]!);
    assert.deepEqual(m.calls.model, [WEB[1]!.value]);
    assert.ok(document.querySelector('[role="slider"]'));
    assert.deepEqual(menuRows(), []);
  } finally {
    await m.unmount();
  }
});

void test("an OpenRouter model uses its catalog effort levels on the slider", async () => {
  const m = await mount(null, [
    {
      ...WEB[0]!,
      value: "openrouter/anthropic/claude-sonnet-4.5",
      reasoning_efforts: ["low", "high"],
    },
  ]);
  try {
    const slider = document.querySelector('[role="slider"]')!;
    assert.equal(slider.getAttribute("aria-valuemax"), "2");
    await React.act(async () => {
      slider.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "End", bubbles: true }));
    });
    assert.deepEqual(m.calls.effort, ["high"]);
    assert.equal(byLabel("Fast mode"), null);
  } finally {
    await m.unmount();
  }
});

void test("every model moves from Default straight to its first reasoning tier", async () => {
  for (const [model, maximum, next] of [
    ["openrouter/anthropic/claude-haiku-5.5", "3", "low"],
    ["openrouter/openai/gpt-5.5", "3", "low"],
    ["openrouter/deepseek/deepseek-v4-pro", "3", "low"],
  ]) {
    const m = await mount(null, [
      {
        ...WEB[0]!,
        value: model!,
        reasoning_efforts: ["none", "low", "medium", "high"],
      },
    ]);
    try {
      const slider = document.querySelector('[role="slider"]')!;
      assert.equal(slider.getAttribute("aria-valuemax"), maximum);
      assert.equal(slider.getAttribute("aria-valuenow"), "0");
      await React.act(async () => {
        slider.dispatchEvent(
          new dom.window.KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }),
        );
      });
      assert.deepEqual(m.calls.effort, [next]);
    } finally {
      await m.unmount();
    }
  }
});

void test("a saved None tier resets to Default and cannot remain on the chip", async () => {
  const m = await mount("none", [{ ...WEB[0]!, reasoning_efforts: ["none", "low", "high"] }]);
  try {
    assert.deepEqual(m.calls.effort, [null]);
    assert.doesNotMatch(m.trigger.textContent ?? "", /None/);
    const slider = document.querySelector('[role="slider"]')!;
    assert.equal(slider.getAttribute("aria-valuenow"), "0");
    assert.equal(slider.getAttribute("aria-valuemax"), "2");
  } finally {
    await m.unmount();
  }
});

void test("search has a placeholder, clear recovery, Escape recovery and direct Enter selection", async () => {
  const m = await mount();
  try {
    await click(byLabel("Choose a model: GPT-5.5")!);
    const input = document.querySelector<HTMLInputElement>('input[aria-label="Search models…"]')!;
    assert.equal(input.placeholder, "Search all models…");
    const setSearch = async (value: string) => {
      await React.act(async () => {
        Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
        input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
    };
    await setSearch("missing");
    await click(byLabel("Clear the search")!);
    assert.equal(input.value, "");
    assert.equal(document.activeElement, input);
    assert.equal(menuRows().length, 2);
    await setSearch("mini gpt");
    assert.deepEqual(menuRows(), ["GPT-5.4 mini"]);
    await React.act(async () => {
      input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    });
    assert.equal(input.value, "");
    assert.equal(document.activeElement, input);
    assert.equal(menuRows().length, 2);
    await setSearch("mini");
    await React.act(async () => {
      input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true, isComposing: true }));
    });
    assert.deepEqual(m.calls.model, []);
    await React.act(async () => {
      input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    });
    assert.equal(m.calls.model.at(-1), LISTED[1]!.value);
    assert.ok(document.querySelector('[role="slider"]'));
    assert.deepEqual(menuRows(), []);
  } finally {
    await m.unmount();
  }
});

for (const [thinking, levels] of [[false, ["low", "high"]], [true, []], [true, ["none"]]] as const) {
  void test(`models without a slider stay listed and name no effort (${thinking}/${levels})`, async () => {
    const unsupported = { ...WEB[0]!, supports_thinking: thinking, reasoning_efforts: [...levels] };
    const m = await mount("high", [unsupported, WEB[1]!], [unsupported, ...WEB.slice(1), SEARCHABLE]);
    try {
      assert.deepEqual(m.calls.model, []);
      assert.deepEqual(m.calls.effort, []);
      assert.equal(m.trigger.textContent?.replace(/^OpenAI/, ""), "GPT-5.5");
      assert.equal(document.querySelector<HTMLElement>('[role="slider"]')?.hidden, true);
      await click(byLabel("Choose a model: GPT-5.5")!);
      assert.deepEqual(menuRows(), ["GPT-5.5", "GPT-5.4 mini"]);
    } finally {
      await m.unmount();
    }
  });
}

void test("a model without effort levels still opens its menu", async () => {
  const m = await mount(null, [{ ...LISTED[0]!, reasoning_efforts: [] }]);
  try {
    assert.equal(m.trigger.disabled, false);
    assert.deepEqual(m.calls.model, []);
    assert.ok(document.querySelector('[role="menu"]'));
  } finally {
    await m.unmount();
  }
});

const OWN_KEY: CatalogModel = { ...LISTED[1]!, byok_provider: "openai" };
const CLI_ROW: CatalogModel = {
  value: "claude-code/opus",
  label: "Opus",
  display_name: "Opus",
  provider: "claude-code",
  supports_thinking: false,
  supports_vision: false,
  available: true,
};

/** An element's text without the titles inside its icons. */
function shownText(el: Element | undefined): string {
  const copy = el?.cloneNode(true) as Element | undefined;
  copy?.querySelectorAll("svg").forEach((icon) => icon.remove());
  return copy?.textContent ?? "";
}

/** Each model row's text and its line under the name, for the open model list. */
function rowNotes(): Array<[string, string]> {
  return [...document.querySelectorAll('[role="menuitem"]')].map((el) => {
    const lines = el.querySelectorAll("span.flex-col > span");
    return [shownText(lines[0]), shownText(lines[1])];
  });
}

async function search(value: string) {
  const input = document.querySelector<HTMLInputElement>('input[aria-label="Search models…"]')!;
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

async function openModelList() {
  await click(document.querySelector<HTMLButtonElement>('button[aria-label^="Choose a model: "]')!);
}

/** The open list's section headers, each with its row names. */
function groups(): Array<[string | null, string[]]> {
  return [...document.querySelectorAll('[role="group"].model-section')].map((group) => [
    group.getAttribute("aria-label"),
    [...group.querySelectorAll("span.flex-col > span")].map((el) => el.textContent ?? ""),
  ]);
}

const sectionSwitch = () => document.querySelector('[role="radiogroup"][aria-label="Model source"]');
const sectionNames = () =>
  [...document.querySelectorAll('[role="radio"]')].map((radio) => radio.getAttribute("aria-label"));

void test("a web list shows credits under All and the account's keys in their own section", async () => {
  const m = await mount(null, [LISTED[0]!, OWN_KEY], undefined, "web");
  try {
    await openModelList();
    assert.ok(sectionSwitch());
    assert.deepEqual(sectionNames(), ["All (1)", "Bring your own key"]);
    assert.deepEqual(rowNotes(), [["GPT-5.5", ""]]);
    await click(byLabel("Bring your own key")!);
    assert.deepEqual(groups(), [["OpenAI key", ["GPT-5.4 mini"]]]);
  } finally {
    await m.unmount();
  }
});

void test("the Local list shows CLI, own-key and Managed sections, each row once", async () => {
  const m = await mount(null, [CLI_ROW, OWN_KEY, LISTED[0]!], undefined, "local");
  try {
    await openModelList();
    assert.deepEqual(sectionNames(), ["CLI", "Bring your own key", "Managed"]);
    const names = () => rowNotes().map(([name]) => name);
    assert.deepEqual(names(), ["Opus"]);
    await click(byLabel("Bring your own key")!);
    assert.deepEqual(groups(), [["OpenAI key", ["GPT-5.4 mini"]]]);
    await click(byLabel("Managed")!);
    assert.deepEqual(names(), ["GPT-5.5"]);
  } finally {
    await m.unmount();
  }
});

void test("a CLI model shows the ultra it lists, and a hosted pick after it goes on at Max", async () => {
  const cli: CatalogModel = {
    ...LISTED[0]!,
    value: "codex-cli/gpt-6",
    label: "GPT-6",
    display_name: "GPT-6",
    provider: "codex-cli",
    reasoning_efforts: ["low", "max", "ultra"],
  };
  const hosted = { ...LISTED[1]!, reasoning_efforts: ["low", "max"] };
  const m = await mount("ultra", [cli, hosted], undefined, "local");
  try {
    assert.match(m.trigger.textContent ?? "", /Ultra/);
    await openModelList();
    await click(byLabel("Managed")!);
    await click(document.querySelector('[role="menuitem"]')!);
    assert.deepEqual(m.calls.effort, ["max"]);
    assert.match(m.trigger.textContent ?? "", /Max/);
  } finally {
    await m.unmount();
  }
});

void test("an ACP agent shows its name, never its raw id", async () => {
  const droid: CatalogModel = { ...CLI_ROW, value: "acp:factory-droid/glm", label: "GLM", display_name: "GLM", provider: "acp:factory-droid" };
  const m = await mount(null, [CLI_ROW, droid], undefined, "local", undefined, undefined, droid.value);
  try {
    // Only the picked model names its CLI; the list shows model names under each CLI.
    assert.equal(shownText(byLabel("Choose a model")!), "Factory Droid · GLM");
    assert.equal(shownText(byLabel("Choose a model: Factory Droid · GLM")!), "Factory Droid · GLM");
    await openModelList();
    assert.deepEqual(groups(), [["Claude Code", ["Opus"]], ["Factory Droid", ["GLM"]]]);
    assert.doesNotMatch(document.body.textContent ?? "", /acp:/);
  } finally {
    await m.unmount();
  }
});

const FX_ROW: CatalogModel = { ...CLI_ROW, value: "fx/kimi-k3", label: "Kimi K3", display_name: "Kimi K3", provider: "fx", service: "Kimi" };

void test("the favorites of every CLI show in one list, and a model names its service", async () => {
  await saveCliModelPrefs("claude-code", { favoriteModels: ["opus"] });
  await saveCliModelPrefs("fx", { favoriteModels: ["kimi-k3"] });
  const other = { ...FX_ROW, value: "fx/glm-6", label: "GLM 6", display_name: "GLM 6", service: "Z.ai" };
  const m = await mount(null, [CLI_ROW, FX_ROW, other], undefined, "local");
  try {
    await openModelList();
    assert.deepEqual(sectionNames(), ["Favorites", "CLI"]);
    assert.deepEqual(rowNotes(), [["Opus", ""], ["Kimi K3", "Kimi"], ["GLM 6", "Z.ai"]]);
    await click(byLabel("Favorites")!);
    assert.deepEqual(rowNotes().map(([name]) => name), ["Opus", "Kimi K3"]);
    await search("z.ai");
    assert.deepEqual(rowNotes().map(([name]) => name), ["GLM 6"]);
  } finally {
    await m.unmount();
    await saveCliModelPrefs("claude-code", { favoriteModels: [] });
    await saveCliModelPrefs("fx", { favoriteModels: [] });
  }
});

void test("a star in the list adds a favorite and takes it back, without a pick or a move of the list", async () => {
  const other = { ...FX_ROW, value: "fx/glm-6", label: "GLM 6", display_name: "GLM 6" };
  await saveCliModelPrefs("fx", { favoriteModels: [] });
  const m = await mount(null, [FX_ROW, other], undefined, "local");
  const names = () => rowNotes().map(([name]) => name);
  try {
    await openModelList();
    assert.deepEqual(names(), ["Kimi K3", "GLM 6"]);
    await click(byLabel("Add GLM 6 to favorites")!);
    assert.equal(byLabel("Remove GLM 6 from favorites")?.getAttribute("aria-pressed"), "true");
    assert.deepEqual(sectionNames(), ["Favorites", "CLI"]);
    assert.deepEqual(names().sort(), ["GLM 6", "Kimi K3"], "the list stays on the CLI section");
    assert.equal(byLabel("Choose a model")!.textContent?.includes("GLM"), false, "a star is no pick");
    await click(byLabel("Favorites")!);
    assert.deepEqual(names(), ["GLM 6"]);
    await click(byLabel("Remove GLM 6 from favorites")!);
    assert.equal(byLabel("Favorites"), null);
    assert.equal(names().length, 2);
  } finally {
    await m.unmount();
    await saveCliModelPrefs("fx", { favoriteModels: [] });
  }
});

void test("only a CLI's model has a star, and only after its favorites are known", async () => {
  const unknown = { ...FX_ROW, value: "kiro/one", label: "One", display_name: "One", provider: "kiro" };
  const m = await mount(null, [FX_ROW, unknown, LISTED[0]!], undefined, "local");
  try {
    await openModelList();
    assert.ok(byLabel("Add Kimi K3 to favorites"));
    assert.equal(byLabel("Add One to favorites"), null);
    await click(byLabel("Managed")!);
    assert.equal(document.querySelector('[role="menuitem"] [aria-pressed]'), null);
  } finally {
    await m.unmount();
  }
});

void test("the menu says which models need a newer CLI and which service is not available", async () => {
  const cliModels: ModelMenuCliModels = {
    state: "ready",
    onRetry() {},
    notes: [
      {
        cli: "claude-code",
        unavailable: [],
        needsUpdate: [
          { id: "opus-6", name: "Opus 6", minVersion: "3.9.0" },
          { id: "haiku-6", name: "Haiku 6", minVersion: "3.10.0" },
        ],
      },
      { cli: "fx", unavailable: ["Z.ai"], needsUpdate: [] },
    ],
  };
  const m = await mount(null, [CLI_ROW, FX_ROW], undefined, "local", undefined, cliModels);
  const notes = () => [...document.querySelectorAll("[data-cli-note]")].map((el) => el.textContent);
  try {
    await openModelList();
    assert.deepEqual(notes(), [
      "Update Claude Code to v3.10.0 or newer to use Opus 6 and Haiku 6.",
      "Z.ai is not available in fx now.",
    ]);
    await search("haiku");
    assert.deepEqual(notes(), ["Update Claude Code to v3.10.0 or newer to use Haiku 6."]);
  } finally {
    await m.unmount();
  }
});

void test("the menu says that Pi and Muse cannot use the app's tools, where their models show", async () => {
  const row = (cli: string): CatalogModel => ({ ...FX_ROW, value: `${cli}/m`, label: `${cli} m`, display_name: `${cli} m`, provider: cli });
  const ready: ModelMenuCliModels = { state: "ready", onRetry() {}, notes: [] };
  const notes = () => [...document.querySelectorAll("[data-cli-note]")].map((el) => el.textContent ?? "");
  const m = await mount(null, [CLI_ROW, row("pi"), row("muse")], undefined, "local", undefined, ready);
  try {
    await openModelList();
    assert.equal(notes().length, 2);
    assert.match(notes()[0]!, /^Muse cannot use Skynet's tools/);
    assert.match(notes()[1]!, /^Pi cannot use Skynet's tools/);
    await search("opus");
    assert.deepEqual(notes(), []);
  } finally {
    await m.unmount();
  }
});

void test("a line too long for the menu shows the CLI as its icon only", async () => {
  const width = Object.getOwnPropertyDescriptor(dom.window.Element.prototype, "scrollWidth")!;
  Object.defineProperty(dom.window.Element.prototype, "scrollWidth", { configurable: true, get: () => 500 });
  const m = await mount(null, [CLI_ROW], undefined, "local");
  try {
    const line = byLabel("Choose a model: Claude Code · Opus")!;
    assert.equal(shownText(line), "Opus");
    // The closed menu's button keeps the full name.
    assert.equal(shownText(byLabel("Choose a model")!), "Claude Code · Opus");
  } finally {
    await m.unmount();
    Object.defineProperty(dom.window.Element.prototype, "scrollWidth", width);
  }
});

void test("a Local list with no Managed rows shows no empty Managed section", async () => {
  const otherKey: CatalogModel = { ...LISTED[0]!, byok_provider: "openai" };
  const m = await mount(null, [CLI_ROW], [CLI_ROW, OWN_KEY, otherKey], "local");
  try {
    await openModelList();
    assert.deepEqual(sectionNames(), ["CLI", "Bring your own key"]);
    assert.deepEqual(rowNotes().map(([name]) => name), ["Opus"]);
    await click(byLabel("Bring your own key")!);
    assert.deepEqual(groups(), [["OpenAI key", ["GPT-5.4 mini", "GPT-5.5"]]]);
  } finally {
    await m.unmount();
  }
});

// SKY-1361: one OpenRouter model under Managed and under the OpenRouter key, with two ids.
const KEYED_GPT: CatalogModel = {
  ...LISTED[0]!,
  value: `openrouter::${LISTED[0]!.value}`,
  byok_provider: "openrouter",
  artificial_analysis_url: "https://artificialanalysis.ai/models/gpt-5-5",
};
const MANAGED_GPT: CatalogModel = {
  ...LISTED[0]!,
  artificial_analysis_url: "https://artificialanalysis.ai/models/gpt-5-5",
};

void test("one model under Managed and under the key picks two different ids", async () => {
  const m = await mount(null, [CLI_ROW, KEYED_GPT, MANAGED_GPT], undefined, "local");
  try {
    await openModelList();
    await click(byLabel("Bring your own key")!);
    assert.deepEqual(groups(), [["OpenRouter key", ["GPT-5.5"]]]);
    await click(document.querySelector('[role="menuitem"]')!);
    assert.equal(m.calls.model.at(-1), KEYED_GPT.value);
    await openModelList();
    assert.equal(byLabel("Bring your own key")!.getAttribute("aria-checked"), "true");
    await click(byLabel("Managed")!);
    await click(document.querySelector('[role="menuitem"]')!);
    assert.equal(m.calls.model.at(-1), MANAGED_GPT.value);
  } finally {
    await m.unmount();
  }
});

void test("only a managed row shows model details, and its click opens Artificial Analysis", async () => {
  const m = await mount(null, [CLI_ROW, KEYED_GPT, MANAGED_GPT], undefined, "local");
  try {
    await openModelList();
    const details = () => document.querySelectorAll('[role="menuitem"] button[aria-label="Model details"]');
    assert.equal(details().length, 0);
    await click(byLabel("Bring your own key")!);
    assert.equal(details().length, 0);
    await click(byLabel("Managed")!);
    assert.equal(details().length, 1);
    // A click on the details opens the model's page and picks nothing; the list stays open.
    const opened: unknown[][] = [];
    const realOpen = dom.window.open;
    dom.window.open = ((...args: unknown[]) => {
      opened.push(args);
      return null;
    }) as typeof dom.window.open;
    const picks = m.calls.model.length;
    try {
      const el = details()[0]!;
      await React.act(async () => {
        for (const type of ["pointerdown", "pointerup"]) {
          el.dispatchEvent(new dom.window.MouseEvent(type, { bubbles: true, cancelable: true }));
        }
        el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, cancelable: true }));
      });
    } finally {
      dom.window.open = realOpen;
    }
    assert.equal(opened[0]?.[0], MANAGED_GPT.artificial_analysis_url);
    assert.equal(m.calls.model.length, picks);
    assert.equal(menuRows().length, 1);
  } finally {
    await m.unmount();
  }
});

void test("model arrows navigate and Escape first folds the list then closes the panel", async () => {
  const m = await mount();
  try {
    await click(byLabel("Choose a model: GPT-5.5")!);
    const row = document.querySelector('[role="menuitem"]')!;
    const slider = document.querySelector('[role="slider"]')!;
    assert.ok(row.compareDocumentPosition(slider) & Node.DOCUMENT_POSITION_FOLLOWING);
    await React.act(async () => {
      (row as HTMLElement).focus();
      row.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }),
      );
      await new Promise((resolve) => setTimeout(resolve, 30));
    });
    assert.equal(document.activeElement?.textContent?.replace(/^OpenAI/, ""), "GPT-5.4 mini");
    await React.act(async () => {
      document.activeElement!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
      );
    });
    assert.ok(document.querySelector('[role="slider"]'));
    assert.deepEqual(menuRows(), []);
    await React.act(async () => {
      document
        .querySelector('[role="slider"]')!
        .dispatchEvent(
          new dom.window.KeyboardEvent("keydown", {
            key: "Escape",
            bubbles: true,
            cancelable: true,
          }),
        );
    });
    assert.equal(document.querySelector('[role="slider"]'), null);
    assert.deepEqual(m.calls.model, []);
  } finally {
    await m.unmount();
  }
});

void test("a model row picks that model", async () => {
  const m = await mount();
  try {
    await click(byLabel("Choose a model: GPT-5.5")!);
    const row = [...document.querySelectorAll('[role="menuitem"]')].find((el) =>
      el.textContent?.endsWith("GPT-5.4 mini"),
    )!;
    await click(row);
    assert.deepEqual(m.calls.model, [LISTED[1]!.value]);
    assert.match(document.querySelector(".effort-charge")?.textContent ?? "", /GPT-5.4 mini/);
    // The model control names the new model while its slider remains available.
    assert.ok(document.querySelector('[role="slider"]'));
    assert.deepEqual(menuRows(), []);
    assert.equal(byLabel("Choose a model: GPT-5.4 mini")?.getAttribute("aria-expanded"), "false");
    await React.act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 30));
    });
    assert.equal(document.activeElement?.getAttribute("role"), "slider");
  } finally {
    await m.unmount();
  }
});

void test("the lightning button toggles fast mode", async () => {
  const m = await mount();
  try {
    const fast = byLabel("Fast mode")!;
    assert.equal(fast.getAttribute("aria-pressed"), "false");
    await click(fast);
    assert.deepEqual(m.calls.fast, [true]);
  } finally {
    await m.unmount();
  }
});

void test("one bolt button: a click turns on Fast, a double-click Ultrafast, a click turns it off", async () => {
  const m = await mount();
  const press = async (detail: number) => {
    const bolt = byLabel("Fast mode") ?? byLabel("Ultrafast mode");
    assert.ok(bolt);
    await React.act(async () => {
      bolt.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, detail }));
    });
  };
  try {
    await press(1);
    assert.deepEqual(m.calls.fast, [true]);
    await press(2);
    assert.deepEqual(m.calls.ultrafast, [true]);
    assert.ok(byLabel("Ultrafast mode"));
    await press(1);
    assert.deepEqual(m.calls.ultrafast, [true, false]);
    assert.deepEqual(m.calls.fast, [true, false]);
    assert.ok(byLabel("Fast mode"));
  } finally {
    await m.unmount();
  }
});

void test("a model without an Ultrafast endpoint shows no Ultrafast toggle", async () => {
  const m = await mount(null, [{ ...WEB[0]!, value: "openrouter/anthropic/claude-opus-5.5" }]);
  try {
    await React.act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 30));
    });
    assert.ok(byLabel("Fast mode"));
    assert.equal(byLabel("Ultrafast mode"), null);
  } finally {
    await m.unmount();
  }
});

void test("OpenRouter priority support enables the fast toggle", async () => {
  const m = await mount(null, [{ ...WEB[0]!, value: "openrouter/anthropic/claude-opus-5.5" }]);
  try {
    const fast = byLabel("Fast mode");
    assert.ok(fast);
    assert.ok(fast.querySelector("svg")?.classList.contains("size-4"));
    await click(fast);
    assert.deepEqual(m.calls.fast, [true]);
  } finally {
    await m.unmount();
  }
});

void test("a pick keeps fast mode on an OpenRouter model with priority support", async () => {
  const opus: CatalogModel = { ...WEB[0]!, value: "openrouter/anthropic/claude-opus-5.5", label: "Opus", display_name: "Opus", provider: "anthropic", supports_fast: undefined };
  const mini: CatalogModel = { ...WEB[1]!, value: "openrouter/openai/gpt-5.4-mini" };
  const m = await mount(null, [opus, mini]);
  const settle = () => React.act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
  try {
    await settle();
    await click(byLabel("Fast mode")!);
    await click(byLabel("Choose a model: Opus")!);
    await click([...document.querySelectorAll('[role="menuitem"]')].find((el) => el.textContent?.endsWith("Opus"))!);
    await settle();
    assert.deepEqual(m.calls.fast, [true]);
    await click(byLabel("Choose a model: Opus")!);
    await click([...document.querySelectorAll('[role="menuitem"]')].find((el) => el.textContent?.endsWith("GPT-5.4 mini"))!);
    await settle();
    assert.deepEqual(m.calls.fast, [true, false]);
  } finally {
    await m.unmount();
  }
});

void test("the right-side reset returns effort to the model default", async () => {
  const m = await mount("high");
  try {
    const reset = byLabel("Reset to the model default");
    assert.ok(reset);
    assert.equal(reset.getAttribute("aria-disabled"), "false");
    assert.ok(byLabel("Fast mode"));
    await click(reset);
    assert.deepEqual(m.calls.effort, [null]);
  } finally {
    await m.unmount();
  }
});

void test("an own-key model has no reset, so the model button spans the whole row", async () => {
  const m = await mount("high", [OWN_KEY]);
  try {
    assert.equal(byLabel("Reset to the model default"), null);
    const pick = document.querySelector<HTMLButtonElement>('button[aria-label^="Choose a model: "]')!;
    assert.equal(pick.previousElementSibling, null);
    assert.equal(pick.nextElementSibling, null);
  } finally {
    await m.unmount();
  }
});

void test("Enter from model search keeps the shared slider", async () => {
  const m = await mount();
  try {
    await click(byLabel("Choose a model: GPT-5.5")!);
    const input = document.querySelector<HTMLInputElement>('input')!;
    await React.act(async () => {
      input.focus();
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, "mini");
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    await React.act(async () => {
      input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    });
    assert.deepEqual(m.calls.model, [LISTED[1]!.value]);
    assert.ok(document.querySelector('[role="slider"]'));
    assert.deepEqual(menuRows(), []);
  } finally {
    await m.unmount();
  }
});

void test("the fast-mode check carries each tier's live price range and drops a malformed one", async () => {
  assert.deepEqual(await getModelFastMode("openrouter/openai/gpt-5.5"), {
    fast: true,
    ultrafast: true,
    fastPrice: [2, 2],
    ultrafastPrice: [3, 5.5],
  });
  assert.deepEqual(await getModelFastMode("openrouter/anthropic/claude-opus-5.5"), {
    fast: true,
    ultrafast: false,
    fastPrice: [2, 2],
    ultrafastPrice: null,
  });
});

void test("the menu shows CLI accounts only when there is a choice", async () => {
  const plain = await mount();
  assert.equal(document.querySelector('[role="group"][aria-label="Account"]'), null);
  await plain.unmount();

  const picks: string[] = [];
  let managed = 0;
  const m = await mount(null, LISTED, undefined, undefined, {
    rows: [
      { id: "first", name: "This Mac", paused: false, disabled: false },
      { id: "work", name: "Work", paused: false, disabled: false, continues: true },
      { id: "old", name: "Old", paused: true, disabled: true },
    ],
    current: "first",
    note: "A new session starts.",
    onPick: (id) => picks.push(id),
    onManage: () => managed++,
  });
  try {
    const group = document.querySelector('[role="group"][aria-label="Account"]')!;
    const item = (name: RegExp) =>
      [...group.querySelectorAll('[role="menuitem"]')].find((el) => name.test(el.textContent ?? ""))!;
    assert.equal(group.querySelector('[role="status"]')?.textContent, "A new session starts.");
    assert.match(item(/Old/).textContent ?? "", /Old · Paused$/);
    assert.equal(item(/Work/).textContent, `Work · ${msg("cli_accounts.menu.continues")}`);
    await click(item(/Old/));
    assert.deepEqual(picks, []);
    await click(item(/Work/));
    assert.deepEqual(picks, ["work"]);
    assert.ok(document.querySelector('[role="menu"]'), "the menu stays open to show the note");
    await click(item(/Manage accounts/));
    assert.equal(managed, 1);
    assert.equal(document.querySelector('[role="menu"]'), null);
  } finally {
    await m.unmount();
  }
});

void test("a list of CLI accounts that did not load says so and can load again", async () => {
  let retries = 0;
  const m = await mount(null, LISTED, undefined, undefined, {
    rows: [],
    current: null,
    note: "Accounts did not load.",
    onRetry: () => retries++,
    onPick: () => {},
    onManage: () => {},
  });
  try {
    const group = document.querySelector('[role="group"][aria-label="Account"]')!;
    assert.equal(group.querySelector('[role="status"]')?.textContent, "Accounts did not load.");
    await click([...group.querySelectorAll('[role="menuitem"]')].find((el) => /again/i.test(el.textContent ?? ""))!);
    assert.equal(retries, 1);
    assert.ok(document.querySelector('[role="menu"]'), "the menu stays open to show the accounts");
  } finally {
    await m.unmount();
  }
});

/** The menu's status texts; its search status is empty without a search. */
const notice = () =>
  [...document.querySelectorAll('[role="menu"] [role="status"]')].map((el) => el.textContent).join("") || undefined;

void test("the menu says that the CLI models load or did not load, and names no default meanwhile", async () => {
  let retries = 0;
  const open = (cliModels: ModelMenuCliModels, start: string | null) =>
    mount(null, LISTED, undefined, "local", undefined, cliModels, start);
  const item = (name: RegExp) =>
    [...document.querySelectorAll('[role="menuitem"]')].find((el) => name.test(el.textContent ?? ""));

  const ready = await open({ state: "ready", onRetry: () => {} }, null);
  const first = ready.trigger.textContent;
  assert.equal(notice(), undefined);
  await ready.unmount();

  const loading = await open({ state: "loading", onRetry: () => {} }, null);
  assert.equal(notice(), "Loading the CLI models…");
  assert.notEqual(loading.trigger.textContent, first);
  assert.equal(item(/Try again|Retry/i), undefined);
  await loading.unmount();

  const failed = await open({ state: "failed", onRetry: () => retries++, pickName: "Own Codex" }, "codex-cli/own");
  try {
    assert.equal(notice(), "Could not load the CLI models.");
    // The chip keeps the user's pick, by the name it had.
    assert.match(failed.trigger.textContent ?? "", /Own Codex/);
    await click(item(/again|retry/i)!);
    assert.equal(retries, 1);
    assert.ok(document.querySelector('[role="menu"]'), "the menu stays open to show the models");
    assert.deepEqual(failed.calls.model, []);
  } finally {
    await failed.unmount();
  }
});

void test("the user can cancel the Antigravity sign-in that a pick started", async () => {
  let cancels = 0;
  const m = await mount(null, LISTED, undefined, "local", undefined, {
    state: "ready",
    onRetry: () => {},
    onCancelAntigravity: () => cancels++,
  });
  try {
    assert.match(notice() ?? "", /Antigravity/);
    await click([...document.querySelectorAll('[role="menuitem"]')].find((el) => el.textContent === "Cancel")!);
    assert.equal(cancels, 1);
  } finally {
    await m.unmount();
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

/** The times that the menu's lists show. */
const listTimes = () =>
  [...document.querySelectorAll('[role="menu"] [role="progressbar"]')].map((el) => el.textContent?.trim());

void test("a slow CLI list shows its time, and only a list that loads teaches the next", async (t) => {
  const pass = clock(t);
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  const onRetry = () => {};
  const m = await mount(null, LISTED, undefined, "local", undefined, { state: "loading", onRetry });
  try {
    await pass(8000);
    assert.deepEqual(listTimes(), ["0:08"]);
    assert.equal(notice(), "Loading the CLI models…", "the time is not in the live region");
    await m.setCliModels({ state: "failed", onRetry });
    assert.deepEqual(listTimes(), []);
    await m.setCliModels({ state: "loading", onRetry });
    await pass(20_000);
    assert.deepEqual(listTimes(), ["0:20"]);
    await m.setCliModels({ state: "ready", onRetry });
    await m.setCliModels({ state: "loading", onRetry });
    await pass(6000);
    assert.match(listTimes()[0] ?? "", /% about 15 sec left/);
  } finally {
    await m.unmount();
  }
});

void test("an Antigravity list that the user stops teaches no time", async (t) => {
  const pass = clock(t);
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  const ready: ModelMenuCliModels = { state: "ready", onRetry: () => {} };
  const runs: ModelMenuCliModels = { ...ready, onCancelAntigravity: () => {} };
  const m = await mount(null, LISTED, undefined, "local", undefined, runs);
  try {
    await pass(20_000);
    assert.deepEqual(listTimes(), ["0:20"]);
    await click([...document.querySelectorAll('[role="menuitem"]')].find((el) => el.textContent === "Cancel")!);
    await m.setCliModels(ready);
    await m.setCliModels(runs);
    await pass(12_000);
    assert.deepEqual(listTimes(), ["0:12"], "the stopped one gives no estimate");
    await m.setCliModels(ready);
    await m.setCliModels(runs);
    await pass(3000);
    assert.match(listTimes()[0] ?? "", /about 10 sec left/, "the one that ends gives it");
  } finally {
    await m.unmount();
  }
});

const LOADS_CLIS = "Loading the CLI models…";
const NO_CLIS = "Could not load the CLI models.";
const NO_ROWS = "No matching modelsTry another name or provider.";
/** Each state of the lists: its texts, its actions, and whether the Web button works; the Local one always does. */
const MENU_STATES: Array<
  [state: string, models: CatalogModel[], cli: "retry" | "loading" | "cancel" | "retryAntigravity" | null, says: string[], action: string | null, opens: boolean]
> = [
  ["models", LISTED, null, [], null, true],
  ["no models", [], null, [NO_ROWS], null, false],
  ["models, loading", LISTED, "loading", [LOADS_CLIS], null, true],
  ["no models, loading", [], "loading", [LOADS_CLIS], null, false],
  ["models, sign-in runs", LISTED, "cancel", ["Antigravity is loading its models. If a browser window opens, sign in there."], "Cancel", true],
  ["no models, sign-in runs", [], "cancel", ["Antigravity is loading its models. If a browser window opens, sign in there.", NO_ROWS], "Cancel", true],
  ["models, error", LISTED, "retry", [NO_CLIS], "Try again", true],
  ["no models, error", [], "retry", [NO_CLIS], "Try again", true],
  ["models, Antigravity error", LISTED, "retryAntigravity", ["Could not load the Antigravity models."], "Try again", true],
  ["no models, Antigravity error", [], "retryAntigravity", ["Could not load the Antigravity models.", NO_ROWS], "Try again", true],
];
for (const side of ["local", "web"] as const)
  for (const [state, models, cli, says, action, opens] of MENU_STATES) {
    void test(`the ${side} menu: ${state}`, async () => {
      const used: string[] = [];
      const use = (name: string) => () => void used.push(name);
      const cliModels: ModelMenuCliModels = {
        state: cli === "loading" ? "loading" : cli === "retry" ? "failed" : "ready",
        onRetry: use("retry"),
        onCancelAntigravity: cli === "cancel" ? use("cancel") : undefined,
        onRetryAntigravity: cli === "retryAntigravity" ? use("retryAntigravity") : undefined,
      };
      const m = await mount(null, models, undefined, side, undefined, cliModels, models[0]?.value ?? null);
      try {
        assert.equal(m.trigger.disabled, !(opens || side === "local"));
        if (m.trigger.disabled) return assert.equal(document.querySelector('[role="menu"]'), null);
        const texts = () =>
          [...document.querySelectorAll('[role="menu"] [role="status"]')].map((el) => el.textContent).filter(Boolean);
        assert.deepEqual(texts(), says);
        // With nothing to say the menu opens at the effort slider.
        if (!says.length) await click(byLabel("Choose a model: GPT-5.5")!);
        const item = (name: string) => [...document.querySelectorAll('[role="menuitem"]')].filter((el) => el.textContent === name);
        for (const name of ["Cancel", "Try again"]) assert.equal(item(name).length, name === action ? 1 : 0, name);
        assert.equal(item("Add provider").length, 0);
        if (action) await click(item(action)[0]!);
        assert.deepEqual(used, action ? [cli] : []);
      } finally {
        await m.unmount();
      }
    });
  }

const KEY_ROW: CatalogModel = {
  ...LISTED[0]!,
  value: "openai::openai/gpt-5.5",
  provider: "openai",
  byok_provider: "openai",
  featured: false,
};
const webMenu = (start: string | null, keys?: CatalogModel[]) =>
  mount(null, null, undefined, undefined, undefined, undefined, start, keys);
const sources = () =>
  [...document.querySelectorAll<HTMLElement>(".model-view-toggle button, .model-view-toggle [role=radio]")].map(
    (el) => el.getAttribute("aria-label") ?? el.textContent ?? "",
  );

void test("a hosted chat lists the saved keys next to Skynet credit, and each row names who pays", async () => {
  const m = await webMenu(null, [KEY_ROW]);
  try {
    await click(document.querySelector('button[aria-label^="Choose a model:"]')!);
    assert.match(sources().join("|"), /Skynet credit/);
    assert.match(sources().join("|"), /Your keys/);
    assert.ok(menuRows().every((row) => row.includes("Skynet credit pays")), menuRows().join("|"));
    const keys = [...document.querySelectorAll(".model-view-toggle button")].find((el) =>
      /Your keys/.test(`${el.getAttribute("aria-label")}${el.textContent}`),
    )!;
    await click(keys);
    assert.equal(menuRows().length, 1);
    assert.match(menuRows()[0]!, /GPT-5\.5.*Your OpenAI key pays/);
    // The payer follows the page's direction, and the model id stays left to right.
    const payer = [...document.querySelectorAll('[role="menuitem"] span')].find(
      (el) => el.textContent === "Your OpenAI key pays",
    )!;
    assert.equal(payer.getAttribute("dir"), "auto");
    await click(document.querySelector('[role="menuitem"]')!);
    assert.equal(m.calls.model.at(-1), KEY_ROW.value);
  } finally {
    await m.unmount();
  }
});

void test("a hosted chat without a saved key shows no key group and no payer", async () => {
  const m = await webMenu(null, []);
  try {
    await click(document.querySelector('button[aria-label^="Choose a model:"]')!);
    assert.doesNotMatch(document.body.textContent ?? "", /Your keys|key pays|credit pays/);
    assert.doesNotMatch(sources().join("|"), /Your keys/);
  } finally {
    await m.unmount();
  }
});

void test("a hosted pick of a deleted key stays, so the next message does not run on credit", async () => {
  for (const keys of [[], [{ ...KEY_ROW, value: "groq::groq/llama", byok_provider: "groq" }]]) {
    const m = await webMenu(KEY_ROW.value, keys);
    try {
      assert.deepEqual(m.calls.model, []);
      assert.match(m.trigger.textContent ?? "", /gpt-5\.5/i);
    } finally {
      await m.unmount();
    }
  }
});

void test("saved keys alone never become the model of a chat with no pick", async () => {
  const m = await webMenu(null, [{ ...KEY_ROW, is_default: true }]);
  try {
    assert.doesNotMatch(m.trigger.textContent ?? "", /key/);
    assert.deepEqual(m.calls.model, []);
  } finally {
    await m.unmount();
  }
});

void test("the 1M context is a switch of the picked CLI model, and picking its row again keeps it", async () => {
  const long = { ...CLI_ROW, value: "claude-code/opus[1m]", label: "Opus 1M", display_name: "Opus 1M" };
  const m = await mount(null, [CLI_ROW, long], undefined, "local");
  const contextButton = (name: string) =>
    [...document.querySelectorAll<HTMLElement>('[role="menu"] button')].find(
      (button) => button.textContent === name,
    )!;
  try {
    await click(contextButton("1M"));
    assert.deepEqual(m.calls.model, [long.value]);
    await openModelList();
    assert.equal(rowNotes().length, 1);
    await click(document.querySelector('[role="menuitem"]')!);
    assert.equal(m.calls.model.at(-1), long.value);
    await click(contextButton("200K"));
    assert.equal(m.calls.model.at(-1), CLI_ROW.value);
  } finally {
    await m.unmount();
  }
});

void test("a CLI model shows only the options it lists, keeps the picks and names a paid speed on the chip", async () => {
  const choice = (id: string, label: string) => ({ id, label, description: "" });
  const codex: CatalogModel = {
    ...CLI_ROW,
    value: "codex-cli/gpt-6",
    supports_fast: false,
    options: [
      {
        id: "service_tier",
        label: "tier",
        description: "",
        type: "select",
        choices: [choice("default", "Standard"), choice("priority", "Priority")],
        default: "default",
      },
      { id: "web", label: "Web access", description: "", type: "boolean", default: true },
    ],
  };
  const m = await mount(null, [codex, CLI_ROW], undefined, "local");
  const saved = () => JSON.parse(dom.window.localStorage.getItem("skynet:model-options") ?? "{}");
  try {
    const toggle = document.querySelector('[role="menu"] [role="switch"]')!;
    assert.equal(toggle.getAttribute("aria-label"), "Web access");
    assert.equal(toggle.getAttribute("aria-checked"), "true");
    await click(toggle);
    assert.equal(toggle.getAttribute("aria-checked"), "false");
    const sub = document.querySelector('[data-slot="dropdown-menu-sub-trigger"]')!;
    assert.match(shownText(sub), /Standard/);
    assert.doesNotMatch(shownText(m.trigger), /Priority/);
    await click(sub);
    const rows = [...document.querySelectorAll('[data-slot="dropdown-menu-sub-content"] [role="menuitem"]')];
    assert.deepEqual(rows.map(shownText), ["Standard", "Priority"]);
    await click(rows[1]!);
    assert.deepEqual(saved(), { "codex-cli/gpt-6": { web: false, service_tier: "priority" } });
    assert.match(shownText(m.trigger), /Priority/);
  } finally {
    await m.unmount();
  }
  const plain = await mount(null, [CLI_ROW], undefined, "local");
  try {
    assert.equal(document.querySelector('[role="menu"] [role="switch"], [data-slot="dropdown-menu-sub-trigger"]'), null);
  } finally {
    await plain.unmount();
  }
});

void test("the effort shows as bars when Settings says so, and its name stays for a screen reader", async () => {
  const model = [{ ...WEB[0]!, reasoning_efforts: ["low", "medium", "high"] }];
  const m = await mount("medium", model);
  try {
    const bars = () => m.trigger.querySelectorAll('[aria-hidden="true"] > .w-0\\.5').length;
    const name = () => [...m.trigger.querySelectorAll("span")].find((el) => el.textContent === "Medium" && !el.children.length)!;
    assert.equal(bars(), 0);
    assert.equal(name().classList.contains("sr-only"), false);
    await React.act(async () => setDevicePrefs({ effortDisplay: "bars" }));
    assert.equal(bars(), 3);
    assert.equal(name().classList.contains("sr-only"), true);
  } finally {
    await React.act(async () => setDevicePrefs({ effortDisplay: "label" }));
    await m.unmount();
  }
});

void test("keys change the group of the open model list and pick a row by its place", async () => {
  const m = await mount(null, [LISTED[0]!, LISTED[1]!, OWN_KEY], undefined, "web");
  setKeyRules([
    { command: "modelPicker.nextProvider", key: "alt+n" },
    { command: "modelPicker.previousProvider", key: "alt+p" },
    { command: "modelPicker.jump.2", key: "alt+2" },
    { command: "modelPicker.jump.9", key: "alt+9" },
  ]);
  const press = async (key: string, code: string) => {
    const event = new dom.window.KeyboardEvent("keydown", { key, code, altKey: true, bubbles: true, cancelable: true });
    await React.act(async () => void document.body.dispatchEvent(event));
    return event.defaultPrevented;
  };
  try {
    assert.equal(await press("2", "Digit2"), false, "the list is closed");
    await openModelList();
    assert.equal(await press("p", "KeyP"), false, "the first group has none before it");
    assert.equal(await press("n", "KeyN"), true);
    assert.deepEqual(groups(), [["OpenAI key", ["GPT-5.4 mini"]]]);
    assert.equal(await press("p", "KeyP"), true);
    assert.equal(await press("9", "Digit9"), false, "no such row");
    assert.equal(await press("2", "Digit2"), true);
    assert.deepEqual(m.calls.model, [LISTED[1]!.value]);
  } finally {
    setKeyRules(null);
    await m.unmount();
  }
});
