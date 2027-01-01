/*
 * Mounts the settings rows of one CLI in jsdom on a fake backend.
 * cli-settings.render.test.ts spawns it through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { CliListChange, CliSettings, CliSettingsField } from "@/shared/lib/api";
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
const { FieldRow, SharedRows } = await import("./CliSettingsFields");
const { useCliSettings } = await import("../hooks/use-cli-settings");
const { msg } = await import("@/shared/lib/messages");
const { act } = React;

after(() => dom.window.close());

const field = (
  key: string,
  kind: CliSettingsField["kind"],
  value: CliSettingsField["value"],
  more = {},
) =>
  ({
    key,
    kind,
    value,
    default: null,
    group: "settings",
    available: true,
    stored: false,
    ...more,
  }) as CliSettingsField;

const FIELDS = () => [
  field("autoSwitchAccount", "toggle", true, { default: true }),
  field("chrome", "toggle", false),
  field("autoCompactTokens", "number", 50_000, { min: 1, max: 900_000, default: 400_000 }),
  field("extraFolders", "paths", ["/a"]),
  field("serverPassword", "secret", null, { stored: true }),
  field("configFolder", "path", "/config", { default: "/home/.cli" }),
];

function Rows() {
  const { settings, save } = useCliSettings("claude-code");
  if (!settings) return null;
  return (
    <>
      {settings.fields.map((each) => (
        <FieldRow key={each.key} field={each} save={save} />
      ))}
      <SharedRows settings={settings} save={save} />
    </>
  );
}

type Change = { env?: Record<string, CliSettings["env"][number]["value"]>; values?: Record<string, CliSettingsField["value"]> };

const CHROME = "Claude in Chrome";
const NUMBER = "Auto-compact limit";
const FOLDERS = "Extra folders";
const SECRET = "Server password";
const REMOVE_SECRET = "Remove saved value";

const flush = () =>
  act(async () => {
    for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
  });

/** The secret sources that the engine knows. */
let sources: object[] = [];
/** The backend keeps the values back, as it does for a browser that used a pairing link. */
let hidden = false;
let unmount = async () => {};
afterEach(async () => {
  sources = [];
  hidden = false;
  await unmount();
});

/** The backend's merge: a null removes a variable, and a rename keeps the place. */
function merged(env: CliSettings["env"], change: NonNullable<Change["env"]>): CliSettings["env"] {
  const has = (name: string) => env.some((each) => each.name === name);
  const gone = Object.keys(change).filter((name) => change[name] === null);
  const added = Object.keys(change).filter((name) => change[name] !== null && !has(name));
  const names = env.map(({ name }) => (gone.includes(name) ? added[gone.indexOf(name)] : name));
  return [...new Set([...names, ...added])].flatMap((name) => {
    if (name === undefined) return [];
    return { name, value: change[name] ?? env.find((each) => each.name === name)!.value };
  });
}

/** The value of a field after a change; a list takes the rows to add and to remove. */
function listAfter(value: CliSettingsField["value"], change: unknown) {
  if (change === null || typeof change !== "object" || Array.isArray(change))
    return change as CliSettingsField["value"];
  const { add, remove } = change as CliListChange;
  const rows = ((value ?? []) as string[]).filter((row) => !remove.includes(row));
  return [...new Set([...rows, ...add])];
}

/** Mount the rows. `answer` holds back, or refuses with a code, the change with that number. */
async function mount(
  answer: (change: number) => Promise<string | void> | string | void = () => {},
) {
  let state = {
    program: null,
    found_program: null,
    env: [
      { name: "ONE", value: hidden ? null : "1" },
      { name: "TWO", value: hidden ? null : "2" },
    ],
    fields: FIELDS(),
  } as unknown as CliSettings;
  const sent: Change[] = [];
  globalThis.fetch = async (input, init) => {
    if (String(input).endsWith("/local/engine/status")) return Response.json({ state: "ready", message: null });
    if (String(input).endsWith("/secretSources/list")) return Response.json({ result: { sources } });
    if (init?.method === "PUT") {
      const change = JSON.parse(String(init.body)) as Change;
      const code = await answer(sent.push(change));
      if (code) return new Response(JSON.stringify({ detail: code, code }), { status: 422 });
      state = {
        ...state,
        env: merged(state.env, change.env ?? {}),
        fields: state.fields.map((each) =>
          change.values && each.key in change.values
            ? { ...each, value: listAfter(each.value, change.values[each.key]!) }
            : each,
        ),
      };
    }
    return new Response(JSON.stringify(state));
  };
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  await act(async () => root.render(<Rows />));
  await flush();
  const named = (label: string, at = 0) => {
    // An element has its name from aria-label, from its label, or from its own text.
    const el = [
      ...host.querySelectorAll<HTMLElement>("[aria-label]:not([role=group]), input, button"),
    ].filter(
      (each) =>
        (each.getAttribute("aria-label") ??
          (each as HTMLInputElement).labels?.[0]?.textContent ??
          each.textContent) === label,
    )[at];
    assert.ok(el, `no ${label}`);
    return el;
  };
  return {
    sent,
    named,
    alerts: () => [...host.querySelectorAll("[role=alert]")].map((el) => el.textContent),
    click: async (label: string, at = 0) => {
      const el = named(label, at);
      await act(async () => {
        el.focus();
        el.click();
      });
      await flush();
    },
    /** Type a value, and leave the field unless `stay` is set. */
    type: async (label: string, value: string, at = 0, stay = false) => {
      const el = named(label, at) as HTMLInputElement;
      const proto =
        el.tagName === "TEXTAREA" ? dom.window.HTMLTextAreaElement : dom.window.HTMLInputElement;
      await act(async () => {
        el.focus();
        Object.getOwnPropertyDescriptor(proto.prototype, "value")!.set!.call(el, value);
        el.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
      if (!stay) await act(async () => el.blur());
      await flush();
    },
  };
}

void test("a variable is added in a form, and an empty name cannot be saved", async () => {
  const m = await mount();
  await m.click("Add variable");
  assert.equal(document.activeElement, m.named("Name"));
  await m.type("Value", "3");
  assert.equal((m.named("Save") as HTMLButtonElement).disabled, true);
  await m.type("Name", " THREE ");
  await m.click("Save");
  assert.deepEqual(m.sent, [{ env: { THREE: "3" } }]);
  assert.throws(() => m.named("Name"), "the form closes");
  assert.equal(document.activeElement, m.named("Add variable"));
  assert.ok(m.named("Edit THREE"));
});

void test("a name that is in the list is not saved a second time", async () => {
  const m = await mount();
  await m.click("Add variable");
  await m.type("Name", "ONE");
  await m.click("Save");
  assert.deepEqual(m.sent, []);
  assert.deepEqual(m.alerts(), ["This name is already in the list."]);
  assert.equal(m.named("Name").getAttribute("aria-invalid"), "true");
  await m.type("Name", "THREE");
  assert.deepEqual(m.alerts(), []);
});

void test("an edited variable keeps its place, also with a new name", async () => {
  const m = await mount();
  await m.click("Edit ONE");
  assert.equal((m.named("Name") as HTMLInputElement).value, "ONE");
  await m.type("Name", "FIRST");
  await m.type("Value", "9");
  await m.click("Save");
  assert.deepEqual(m.sent, [{ env: { ONE: null, FIRST: "9" } }]);
  const names = [...document.querySelectorAll("code")].map((each) => each.textContent);
  assert.deepEqual(names, ["FIRST", "TWO"]);
});

void test("a key can stay in a secret source, and the row shows only its place", async () => {
  sources = [{ id: "s1", name: "Work", account: "a.test", uses: [] }];
  const m = await mount();
  await m.click("Add variable");
  await m.type("Name", "OPENAI_API_KEY");
  await m.click(msg("secret_sources.from_source"));
  await m.type(msg("secret_sources.reference"), "not-a-place");
  assert.equal((m.named("Save") as HTMLButtonElement).disabled, true);
  await m.type(msg("secret_sources.reference"), "op://vault/api/key");
  await m.click("Save");
  const place = { provider: "s1", reference: "op://vault/api/key" };
  assert.deepEqual(m.sent, [{ env: { OPENAI_API_KEY: place } }]);
  assert.ok(document.body.textContent?.includes("op://vault/api/key"));
  await m.click("Edit OPENAI_API_KEY");
  assert.equal(
    (m.named(msg("secret_sources.reference")) as HTMLInputElement).value,
    "op://vault/api/key",
  );
});

void test("a value that the backend keeps back stays as it is, and a new name needs a new value", async () => {
  hidden = true;
  const m = await mount();
  assert.equal(document.querySelectorAll("bdi").length, 2);
  assert.ok([...document.querySelectorAll("bdi")].every((each) => each.textContent === "••••••"));
  await m.click("Edit ONE");
  const value = () => m.named("Value") as HTMLInputElement;
  assert.deepEqual([value().value, value().placeholder], ["", msg("cli_settings.env.stored")]);
  await m.type("Name", "FIRST");
  assert.equal((m.named("Save") as HTMLButtonElement).disabled, true);
  await m.type("Name", "ONE");
  await m.type("Value", "9");
  await m.type("Value", "");
  await m.click("Save");
  assert.deepEqual(m.sent, [], "an empty field keeps the saved value");
  assert.throws(() => m.named("Value"), "the form closes");
  await m.click("Edit TWO");
  await m.type("Value", "9");
  await m.click("Save");
  assert.deepEqual(m.sent, [{ env: { TWO: "9" } }]);
});

void test("a cancelled edit saves nothing", async () => {
  const m = await mount();
  await m.click("Edit ONE");
  await m.type("Value", "9");
  await m.click("Cancel edit");
  assert.deepEqual(m.sent, []);
  assert.throws(() => m.named("Value"));
});

void test("an API key is refused, and the form keeps the text and says why", async () => {
  const m = await mount(() => "env_credential");
  await m.click("Add variable");
  await m.type("Name", "OPENAI_API_KEY");
  await m.type("Value", "not-a-key");
  await m.click("Save");
  assert.deepEqual(m.alerts(), ["Keys and tokens are not allowed here. Use the CLI's sign-in."]);
  assert.equal((m.named("Value") as HTMLInputElement).value, "not-a-key");
  assert.throws(() => m.named("Edit OPENAI_API_KEY"));
});

void test("a refused value marks the value field too", async () => {
  const m = await mount(() => "env_value");
  await m.click("Add variable");
  await m.type("Name", "THREE");
  await m.type("Value", "bad");
  await m.click("Save");
  assert.equal(m.alerts().length, 1);
  assert.equal(m.named("Value").getAttribute("aria-invalid"), "true");
});

void test("the error of a removal goes when a later save works", async () => {
  const m = await mount((change) => (change === 1 ? "env_value" : undefined));
  const removalError = () => document.querySelector("p[role=status]")?.textContent;
  await m.click("Remove variable", 0);
  assert.ok(removalError());
  await m.click("Add variable");
  await m.type("Name", "THREE");
  await m.click("Save");
  assert.ok(m.named("Edit THREE"));
  assert.equal(removalError(), undefined);
});

void test("with the form open, the removal of the last variable moves the focus to the form", async () => {
  const m = await mount();
  await m.click("Add variable");
  await m.click("Remove variable", 0);
  await m.click("Remove variable", 0);
  assert.deepEqual(m.sent, [{ env: { ONE: null } }, { env: { TWO: null } }]);
  assert.ok(document.activeElement === m.named("Name"), "the focus is lost");
});

void test("a removal of the variable in the form closes the form", async () => {
  const m = await mount();
  await m.click("Edit ONE");
  await m.click("Remove variable", 0);
  assert.deepEqual(m.sent, [{ env: { ONE: null } }]);
  assert.throws(() => m.named("Name"));
});

void test("a second change of the variables waits, so it cannot bring a removed one back", async () => {
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  const m = await mount((change) => (change === 1 ? held : undefined));
  await m.click("Remove variable", 0);
  await m.click("Remove variable", 1);
  release();
  await flush();
  assert.deepEqual(m.sent, [{ env: { ONE: null } }], "the click during the save does nothing");
  await m.click("Remove variable", 0);
  assert.deepEqual(m.sent[1], { env: { TWO: null } });
});

void test("a stored secret that is not removed says so", async () => {
  const m = await mount(() => "value");
  await m.click(REMOVE_SECRET);
  assert.deepEqual(m.sent, [{ values: { serverPassword: null } }]);
  assert.equal(m.alerts().length, 1);
  assert.ok(m.named(SECRET).getAttribute("aria-describedby"));
});

for (const [label, wrong, right] of [
  [NUMBER, "7", "50000"],
  [FOLDERS, "/b", "/a"],
] as const) {
  void test(`${label}: the error is tied to the field, and goes when the saved value is back`, async () => {
    const m = await mount(() => "value");
    await m.type(label, wrong);
    assert.equal(m.alerts().length, 1);
    const input = m.named(label);
    assert.equal(input.getAttribute("aria-invalid"), "true");
    assert.ok(document.getElementById(input.getAttribute("aria-describedby") ?? "none"));
    await m.type(label, right);
    assert.equal(m.sent.length, 1);
    assert.deepEqual(m.alerts(), []);
  });
}

/** Give the page the Mac app's picker, which answers `path`. Returns the kinds that it was asked for. */
function picker(path: string | null): string[] {
  const kinds: string[] = [];
  const bridge = {
    pickPath: async (kind: string) => {
      kinds.push(kind);
      return path;
    },
  };
  Object.assign(dom.window, { skynetDesktop: bridge });
  return kinds;
}
afterEach(() => void Reflect.deleteProperty(dom.window, "skynetDesktop"));

for (const [label, button, kind, change] of [
  ["Program path", "Program path: Choose file…", "file", { program: "/picked" }],
  ["Config folder", "Config folder: /config", "folder", { values: { configFolder: "/picked" } }],
  [FOLDERS, "Add folder", "folder", { values: { extraFolders: { add: ["/picked"], remove: [] } } }],
] as const) {
  void test(`${label}: a picked path is saved at once, and a cancelled pick changes nothing`, async () => {
    const kinds = picker("/picked");
    const m = await mount();
    await m.click(button);
    assert.deepEqual(kinds, [kind]);
    assert.deepEqual(m.sent, [change]);
    assert.equal(m.named(`${label}: /picked`).textContent, "/picked");
    await unmount();
    picker(null);
    const again = await mount();
    await again.click(button);
    assert.deepEqual(again.sent, []);
    assert.deepEqual(again.alerts(), []);
  });
}

void test("a cleared path goes back to the default, and the field takes the focus", async () => {
  picker(null);
  const m = await mount();
  await m.click("Clear");
  assert.deepEqual(m.sent, [{ values: { configFolder: null } }]);
  assert.equal(document.activeElement, m.named("Config folder: /home/.cli"));
  assert.throws(() => m.named("Clear"));
});

void test("the switch to another account is on, and a click turns it off", async () => {
  const m = await mount();
  const toggle = () => m.named("Switch accounts automatically").getAttribute("aria-checked");
  assert.equal(toggle(), "true");
  await m.click("Switch accounts automatically");
  assert.deepEqual(m.sent, [{ values: { autoSwitchAccount: false } }]);
  assert.equal(toggle(), "false");
});

void test("an empty number field shows the CLI's default", async () => {
  await mount();
  assert.ok(document.querySelector('input[placeholder="400000"], input[placeholder="400,000"]'));
});

void test("without the Mac app's picker the user types the paths", async () => {
  const m = await mount();
  assert.equal(m.named("Program path").tagName, "INPUT");
  assert.equal(m.named("Config folder").tagName, "INPUT");
  await m.click("Add folder");
  assert.deepEqual(m.sent, []);
  assert.equal(document.activeElement, m.named(FOLDERS, 1));
  await m.type(FOLDERS, "/b", 1);
  assert.deepEqual(m.sent, [{ values: { extraFolders: { add: ["/b"], remove: [] } } }]);
});

void test("changes reach the backend one after the other, and the last one shows", async () => {
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  const m = await mount((change) => (change === 1 ? held : undefined));
  await m.click(CHROME);
  await m.click(CHROME);
  assert.deepEqual(m.sent, [{ values: { chrome: true } }], "the second change waits");
  release();
  await flush();
  assert.deepEqual(m.sent, [{ values: { chrome: true } }, { values: { chrome: false } }]);
  assert.equal(m.named(CHROME).getAttribute("aria-checked"), "false");
});

for (const [label, first, second, saved] of [
  [NUMBER, "60000", "70000", "50000"],
  [FOLDERS, "/b", "/c", "/a"],
] as const) {
  for (const next of [second, saved]) {
    void test(`${label}: an edit to ${next} during an open save is kept and saved`, async () => {
      let release = () => {};
      const held = new Promise<void>((resolve) => (release = resolve));
      const m = await mount((change) => (change === 1 ? held : undefined));
      await m.type(label, first);
      // The new text can still be unsaved when the answer of the first save arrives.
      await m.type(label, next, 0, true);
      release();
      await flush();
      await act(async () => m.named(label).blur());
      await flush();
      assert.equal(m.sent.length, 2);
      assert.ok(JSON.stringify(m.sent[1]).includes(next));
      const value = (m.named(label) as HTMLInputElement).value;
      assert.equal(label === NUMBER ? value.replace(/\D/g, "") : value, next);
    });
  }
}
