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
  Element: dom.window.Element,
  Node: dom.window.Node,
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
  localMode: false,
};

const skill = (name: string, more: Record<string, unknown> = {}) => ({
  id: `id-${name}`,
  name,
  description: `About ${name}`,
  enabled: true,
  listed: true,
  ...more,
});
// eslint-disable-next-line no-restricted-syntax -- a skill name is user content, not interface text
const HEBREW = "פריסה";
let stored = [skill("deploy"), skill(HEBREW, { listed: false }), skill("off", { enabled: false })];
// Each change waits here until the test answers it.
const changes: Array<{
  method: string;
  path: string;
  body: RequestInit["body"];
  reply: (body: unknown, status?: number) => void;
}> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname;
  const answer = (body: unknown, status = 200) =>
    status === 204
      ? new Response(null, { status })
      : new Response(JSON.stringify(body), {
          status,
          headers: { "Content-Type": "application/json" },
        });
  const method = init?.method ?? "GET";
  if (path === "/agent/skills" && method === "GET") return answer({ skills: stored });
  if (!path.startsWith("/agent/skills")) throw new Error(`unexpected request ${path}`);
  return new Promise<Response>((done) => {
    changes.push({
      method,
      path,
      body: init?.body,
      reply: (body, status) => done(answer(body, status)),
    });
  });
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
const { forgetResource } = await import("@/shared/hooks/use-cached-resource");
const { LocaleProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { ACCOUNT_SKILLS_KEY } = await import("@/shared/lib/account-skills");
const { rememberLayout, resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { SkillsTab } = await import("./SkillsTab");
const { useLocalSkills } = await import("@/features/local-runtime");
after(() => dom.window.close());

const NO_CLI = { provider: null, account: null };

/** What the composer's "@" menu gets on the web, in a plain chat and in one whose agent loads no skills. */
function Composer() {
  const plain = useLocalSkills(null, null, NO_CLI, false);
  const hidden = useLocalSkills(null, null, NO_CLI, true);
  return (
    <output>
      {plain?.map((item) => item.name).join(",")}|{hidden ? "shown" : "none"}
    </output>
  );
}

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 0)));
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find(
    (node) => (node.getAttribute("aria-label") ?? node.textContent) === label,
  );
const click = async (label: string) => {
  const found = button(label);
  assert.ok(found, `a button "${label}"`);
  await React.act(async () => found.click());
  await settle();
};
const answer = async (body: unknown, status?: number) => {
  await React.act(async () => changes.at(-1)!.reply(body, status));
  await settle();
};
/** Pick files in one of the two inputs, as the browser's dialog does. */
const pick = async (selector: string, files: Array<{ name: string; path?: string }>) => {
  const input = document.querySelector<HTMLInputElement>(selector)!;
  const picked = files.map(({ name, path = "" }) =>
    Object.defineProperty(new File(["x"], name), "webkitRelativePath", { value: path }),
  );
  Object.defineProperty(input, "files", { configurable: true, value: picked });
  await React.act(async () =>
    input.dispatchEvent(new dom.window.Event("change", { bubbles: true })),
  );
  await settle();
};

void test("a tab that was empty waits in the shape of its empty state", async () => {
  rememberLayout(ACCOUNT_SKILLS_KEY, 0);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  // A synchronous render shows the first paint, before the read has its answer.
  React.act(() =>
    root.render(
      <LocaleProvider initialLocale="en">
        <SkillsTab />
      </LocaleProvider>,
    ),
  );
  try {
    assert.ok(
      container
        .querySelector('[role="status"]')!
        .textContent!.includes(msg("settings.skills.empty")),
    );
    await settle();
    assert.equal(container.querySelector('[role="status"]'), null);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
    resetLayoutHintsForTests();
    forgetResource(ACCOUNT_SKILLS_KEY);
  }
});

void test("the tab lists, turns off, deletes and adds skills, and the composer follows", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const composer = () => container.querySelector("output")!.textContent;
  const states = () =>
    [...container.querySelectorAll('button[role="switch"]')].map((node) =>
      node.getAttribute("aria-checked"),
    );
  try {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <SkillsTab />
          <Composer />
          <ToastContainer />
        </LocaleProvider>,
      ),
    );
    await settle();
    assert.deepEqual(states(), ["true", "true", "false"]);
    assert.equal(
      composer(),
      `deploy,${HEBREW}|none`,
      "no skill that is off, and none in a chat without skills",
    );
    // The isolate takes the direction of the name, so the "$" stays before a Latin and a Hebrew name.
    assert.ok(container.textContent!.includes(`\u2068$${HEBREW}\u2069`));
    assert.equal(container.textContent!.match(/Loads only/g)!.length, 1);

    await click("Turn deploy on or off");
    assert.equal(changes.at(-1)!.method, "PATCH");
    assert.equal(changes.at(-1)!.path, "/agent/skills/id-deploy");
    assert.equal(changes.at(-1)!.body, '{"enabled":false}');
    assert.ok(button(msg("settings.skills.add_folder"))!.disabled, "one action at a time");
    assert.deepEqual(states(), ["false", "true", "false"], "the switch moves before the answer");
    const waiting = changes.length;
    await click("Turn deploy on or off");
    assert.equal(changes.length, waiting, "a second click waits for the answer");
    await answer({ detail: "" }, 500);
    assert.deepEqual(states(), ["true", "true", "false"], "a failed change goes back");

    await click("Turn deploy on or off");
    // The next list read still has the old state: the answer to the change wins until a read confirms it.
    stored = [skill("deploy", { enabled: false }), ...stored.slice(1)];
    await answer(stored[0]);
    assert.deepEqual(states(), ["false", "true", "false"]);
    assert.equal(composer(), `${HEBREW}|none`);

    // Nothing is deleted before the user confirms.
    const before = changes.length;
    await click("Delete off");
    assert.equal(changes.length, before);
    assert.ok(document.body.textContent!.includes("\u2068off\u2069"));
    await click(msg("settings.skills.delete"));
    assert.equal(changes.at(-1)!.method, "DELETE");
    assert.equal(changes.at(-1)!.path, "/agent/skills/id-off");
    stored = stored.slice(0, 2);
    await answer(null, 204);
    assert.equal(states().length, 2);

    const folder = 'input[type="file"][webkitdirectory]';
    await pick(folder, [
      { name: "SKILL.md", path: "new/SKILL.md" },
      { name: ".DS_Store", path: "new/.DS_Store" },
      { name: "run.sh", path: "new/scripts/run.sh" },
    ]);
    const form = changes.at(-1)!.body as FormData;
    assert.equal(changes.at(-1)!.method, "POST");
    assert.deepEqual(JSON.parse(String(form.get("paths"))), ["new/SKILL.md", "new/scripts/run.sh"]);
    assert.equal(form.getAll("files").length, 2);
    stored = [...stored, skill("new")];
    await answer(skill("new"), 201);
    assert.equal(composer(), `${HEBREW},new|none`);

    await pick('input[accept=".md"]', [{ name: "SKILL.md" }]);
    assert.equal((changes.at(-1)!.body as FormData).get("paths"), '["SKILL.md"]');
    await answer({ code: "agent.skill.name_taken", params: { name: "new" }, detail: "" }, 409);
    assert.match(document.body.textContent!, /already have a skill named/);

    // A folder that is too large gets the reason with no upload.
    const sent = changes.length;
    await pick(
      folder,
      Array.from({ length: 201 }, (_, i) => ({ name: `${i}`, path: `big/${i}` })),
    );
    assert.equal(changes.length, sent);
    assert.match(document.body.textContent!, /too many files/);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});
