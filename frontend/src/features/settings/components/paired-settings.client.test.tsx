/*
 * Opens Settings in a browser that used a pairing link. Each tab makes only calls that the backend opens to it,
 * and shows nothing that only the owner has. paired-settings.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { PAIRED_ENV, pairedFetch, READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://mac.test/",
  pretendToBeVisual: true,
});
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
dom.window.Element.prototype.scrollIntoView = () => undefined;
// jsdom has no canvas, and writes an error for each try.
dom.window.HTMLCanvasElement.prototype.getContext = () => null;
const from = dom.window as unknown as Record<string, unknown>;
for (const name of [
  "HTMLElement",
  "HTMLInputElement",
  "HTMLTextAreaElement",
  "HTMLStyleElement",
  "SVGElement",
  "Element",
  "Node",
  "NodeFilter",
  "Event",
  "MouseEvent",
  "KeyboardEvent",
  "CustomEvent",
  "MutationObserver",
  "DocumentFragment",
  "ShadowRoot",
  "customElements",
  "sessionStorage",
  "localStorage",
  "matchMedia",
  "location",
  "history",
])
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value: from[name] });
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IntersectionObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
Object.assign(dom.window, { __APP_MESSAGES__: buildActiveCatalog("en"), __APP_ENV__: PAIRED_ENV });

// An owner route is answered in the page (owner-routes.ts) with this refusal, before any request.
let ownerCalls = 0;
const RealResponse = globalThis.Response;
globalThis.Response = new Proxy(RealResponse, {
  construct(target, args: ConstructorParameters<typeof Response>) {
    if (args[1]?.status === 403) {
      ownerCalls += 1;
    }
    return Reflect.construct(target, args) as Response;
  },
});
const CLEANUP = {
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
const ENGINE: Record<string, unknown> = {
  "models/listClis": [],
  "models/preferences": { favorites: [], defaultModel: null, fallbackModel: null },
  "storage/cleanup": CLEANUP,
  "storage/changeCleanup": CLEANUP,
  "storage/lastCleanup": null,
  "chatSettings/get": { responseStreaming: "paragraph", continueAfterRestart: false },
  "browser/agentAccess": { on: true, folder: null },
  "issueTrackers/list": { accounts: [], folders: [] },
  "secretSources/list": { sources: [], environmentFile: null, signIn: null },
  "sourceControl/mergeMethod": { general: null, own: null },
  "projects/defaultModel": { account: "claudeAgent", model: "opus" },
  "projects/repositories": [],
  "projects/suggestedRepositories": [],
  "worktrees/layoutCommands": [],
  "devices/agentAccess": { on: true, folder: null },
  "projectRules/get": {
    own: [],
    rules: {
      titleInstructions: "",
      commitModel: null,
      commitStyle: { mode: "repo_conventions", instructions: "", useTemplates: false },
      branchMode: "static",
      branchPrefix: "",
      branchInstructions: "",
      doneAfterDays: null,
      doneOnMerge: false,
      keepWithPullRequest: false,
      textModel: { account: "claudeAgent", model: "opus" },
      guideModel: null,
      guideInstructions: "",
      permissionMode: "ask",
      responseStreaming: "paragraph",
      continueAfterRestart: false,
      startFromRemote: false,
      submodules: null,
      envMode: null,
      worktreeCleanup: {
        keepWhen: "any-local-files",
        worktreeAfterDays: null,
        worktreeSettledAfterDays: null,
        worktreeOnMerge: false,
        worktreeOnDelete: false,
        worktreeUnchanged: false,
      },
      accounts: {},
    },
  },
  "worktrees/fastCheckout": false,
  "wrapped/read": { prompts: 0 },
  "traceServer/read": {
    saved: { traces: "", metrics: "", logs: "" },
    running: { traces: "", metrics: "", logs: "" },
  },
};
const ENGINE_LISTS =
  /^(mcp\/servers|textGeneration\/generators|usage\/(limits|accounts)|(providers|deviceHosts|voiceWords|usageSources)\/list)$/;
const LISTS = /\/(accounts|models|commands|providers)$/;
/** What the page saved. */
const saved: unknown[] = [];
const { fetch, sent, refused } = pairedFetch((call, body) => {
  if (call === "GET /local/engine/status") return { state: "ready", accounts: [] };
  if (call === "GET /agent/conversations")
    return [
      {
        id: "c1",
        title: "One",
        workspace: { repo_provider: "local", repo_path: "/work/app" },
        updated_at: "2026-12-01T00:00:00Z",
      },
    ];
  if (call === "GET /local/host-cli/providers")
    return {
      providers: [
        { id: "claude-code", name: "Claude Code", label: "Claude Code", kind: "cli", installed: true, enabled: true, detected: true },
      ],
    };
  if (call === "GET /local/host-cli/models") return { models: [{ value: "claude-code/opus", label: "Opus" }] };
  if (call.endsWith("/local/host-cli/providers/claude-code/settings")) {
    if (call.startsWith("PUT")) saved.push(body);
    return {
      provider_id: "claude-code",
      program: null,
      found_program: null,
      env: [{ name: "REGION", value: null }],
      fields: [],
    };
  }
  if (call === "POST /local/engine/v1/models/setDefault") saved.push(body);
  if (call === "GET /local/host-cli/accounts")
    return { accounts: { "claude-code": [{ id: "first", name: "", default: true, paused: false }] }, chat: {} };
  // A lost stream opens again without end, and keeps this process open. This error is the last one.
  if (/^POST \/local\/engine\/v1\/.*\/watch/.test(call))
    return new Response('{"type":"error","error":{"code":"not_in_this_test","message":""}}\n');
  const method = call.split("/v1/")[1];
  if (method && method in ENGINE) return { result: ENGINE[method] };
  if (method && ENGINE_LISTS.test(method)) return { result: [] };
  if (LISTS.test(call)) return [];
  return {};
});
globalThis.fetch = fetch;

registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css") ? { format: "module", source: "", shortCircuit: true } : next(url, context),
});

const { createRoot } = await import("react-dom/client");
const { SessionContext } = await import("next-auth/react");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { ThemeProvider } = await import("@/shared/providers/theme-provider");
const { ExperienceProvider } = await import("@/features/experience");
const { UserPrefsProvider } = await import("../hooks/use-user-prefs");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { SettingsModal } = await import("./SettingsModal");
const { SettingsModalProvider, useSettingsActions } = await import("../hooks/use-settings-modal");
const { OWNER_ROWS, visibleSettingsTabs } = await import("../lib/tabs");
type Tab = ReturnType<typeof visibleSettingsTabs>[number];
const { act } = React;

let openTo: (tab: Tab) => void;
function Opener() {
  const actions = useSettingsActions();
  React.useEffect(() => {
    openTo = actions.openTo;
  });
  return null;
}
const container = document.createElement("div");
document.body.append(container);
// A tab that breaks shows no control, and a tab without a control has nothing that the backend can refuse.
const crashes: string[] = [];
const crashed = (error: unknown) => void crashes.push(String(error));
const root = createRoot(container, { onCaughtError: crashed, onUncaughtError: crashed });
act(() =>
  root.render(
    <AppRouterContext.Provider value={{ push() {}, replace() {}, prefetch() {} } as never}>
    <SessionContext.Provider value={{ status: "authenticated", data: { user: { name: "Owner" } }, update: async () => null } as never}>
      <LocaleProvider initialLocale="en">
        <UserPrefsProvider>
          <ThemeProvider>
            <TooltipProvider>
              <SettingsModalProvider>
                <ExperienceProvider>
                  <Opener />
                  <SettingsModal />
                </ExperienceProvider>
              </SettingsModalProvider>
            </TooltipProvider>
          </ThemeProvider>
        </UserPrefsProvider>
      </LocaleProvider>
    </SessionContext.Provider>
    </AppRouterContext.Provider>,
  ),
);
after(() => {
  act(() => root.unmount());
  // Empties the queue of page events, whose timer needs the window.
  dom.window.dispatchEvent(new dom.window.Event("pagehide"));
  dom.window.close();
});

for (const tab of visibleSettingsTabs(false)) {
  void test(`a paired browser may do all that the ${tab} tab shows`, { timeout: 20_000 }, async () => {
    refused.length = 0;
    ownerCalls = 0;
    act(() => openTo(tab));
    await act(() => new Promise((done) => setTimeout(done, 150)));
    const panel = document.querySelector("[role=tabpanel][data-state=active]");
    const text = panel?.textContent ?? "";
    assert.ok(text.length > 10, "the tab is empty");
    assert.deepEqual(crashes, []);
    assert.deepEqual([...new Set(refused)], []);
    assert.equal(ownerCalls, 0);
    const titles = [...(panel?.querySelectorAll("h2, h3, p, label, span") ?? [])].map((each) => each.textContent);
    // The engine's own "Continue chats" row in the Chat tab has the words of the row of the app.
    const ownerRows = OWNER_ROWS.filter((key) => key !== "settings.upkeep.restart" && titles.includes(msg(key)));
    assert.deepEqual(ownerRows, []);
  });
}

void test("a paired browser saves a variable and the default model of a CLI", { timeout: 20_000 }, async () => {
  refused.length = 0;
  ownerCalls = 0;
  const settle = () => act(() => new Promise((done) => setTimeout(done, 150)));
  const button = (name: string) => {
    const found = [...document.querySelectorAll<HTMLElement>("[role=tabpanel] button")].find((each) =>
      [each.getAttribute("aria-label"), each.textContent].includes(name),
    );
    assert.ok(found, `no ${name}`);
    return found;
  };
  const click = async (name: string) => {
    act(() => button(name).click());
    await settle();
  };
  act(() => openTo("clis"));
  await settle();
  await click(msg("cli_settings.advanced"));
  await click(msg("cli_settings.env.remove"));
  assert.deepEqual(saved, [{ env: { REGION: null } }]);
  await click(msg("cli_models.settings.title"));
  await click(formatMsg("cli_models.settings.make_default", { name: "Opus" }));
  assert.deepEqual(saved[1], { args: [{ account: "claudeAgent", model: "opus" }] });
  assert.deepEqual([...new Set(refused)], []);
  assert.equal(ownerCalls, 0);
  // The backend itself gives the saved settings to the engine.
  assert.equal(sent.includes("POST /local/host-cli/accounts/engine"), false);
});

void test("with a link that only reads, the settings say so and ask for nothing that is refused", { timeout: 60_000 }, async () => {
  Object.assign(dom.window, { __APP_ENV__: READ_ONLY_ENV });
  refused.length = 0;
  for (const tab of visibleSettingsTabs(false)) {
    act(() => openTo(tab));
    await act(() => new Promise((done) => setTimeout(done, 150)));
    assert.ok(document.querySelector("[role=dialog]")?.textContent?.includes(msg("phone_access.read_only.settings")), tab);
  }
  assert.deepEqual([...new Set(refused)], []);
});

const settled = () => act(() => new Promise((done) => setTimeout(done, 20)));
const activePanel = () => document.querySelector("[role=tabpanel][data-state=active]");
const shownName = (each: Element) =>
  (each.getAttribute("aria-label") || each.textContent || each.getAttribute("placeholder") || each.getAttribute("role") || "").slice(0, 60);

/** How many controls the presses used. */
let pressed = 0;

/** Uses each control of the tab that is on, as a person does. Gives the names of those that the backend refused. */
async function pressAll(tab: Tab): Promise<string[]> {
  const blamed: string[] = [];
  const tried = new Set<string>();
  const blame = (each: string) => {
    blamed.push(...[...new Set(refused)].map((call) => `${tab}: ${each} -> ${call}`));
    refused.length = 0;
  };
  // A press can show more controls. The bound stops a list that grows without end.
  for (let turn = 0; turn < 150; turn += 1) {
    const controls = [...(activePanel()?.querySelectorAll<HTMLElement>("button, input, textarea, [role=switch]") ?? [])];
    const next = controls.find((each, at) => !each.matches(":disabled") && !tried.has(`${shownName(each)}#${at}`));
    if (!next) break;
    tried.add(`${shownName(next)}#${controls.indexOf(next)}`);
    const name = shownName(next);
    pressed += 1;
    if (next.matches("input:not([type=checkbox]):not([type=radio]), textarea")) {
      const field = next as HTMLInputElement;
      const kind = field.tagName === "TEXTAREA" ? dom.window.HTMLTextAreaElement : dom.window.HTMLInputElement;
      act(() => {
        field.focus();
        Object.getOwnPropertyDescriptor(kind.prototype, "value")!.set!.call(field, field.type === "number" ? "7" : "https://new.test");
        field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
      act(() => field.blur());
    } else if (next.matches("[role=combobox], [aria-haspopup=menu]")) {
      act(() => void next.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
      await settled();
      const choices = [...document.querySelectorAll<HTMLElement>("[role=option], [role=menuitem], [role=menuitemradio]")];
      const other = choices.find((each) => each.getAttribute("aria-selected") !== "true" && each.dataset.state !== "checked");
      act(() => void other?.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
    } else act(() => next.click());
    await settled();
    const dialogs = [...document.querySelectorAll<HTMLElement>("[role=alertdialog], [role=dialog]")].slice(1);
    for (const dialog of dialogs.reverse()) {
      // The last enabled button of a question says yes.
      const yes = dialog.matches("[role=alertdialog]")
        ? [...dialog.querySelectorAll<HTMLButtonElement>("button:enabled")].at(-1)
        : undefined;
      act(() => yes?.click());
      await settled();
      act(() => void document.activeElement?.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
      await settled();
    }
    blame(name);
    if (!activePanel()) act(() => openTo(tab));
  }
  return blamed;
}

void test("each setting that a person can change in a paired browser is one that the link allows", { timeout: 240_000 }, async () => {
  const wrong: string[] = [];
  const used: number[] = [];
  for (const more of ["", "orchestration:operate", "settings:write", "providers:manage"]) {
    Object.assign(dom.window, { __APP_ENV__: { ...READ_ONLY_ENV, pairedScopes: `${READ_ONLY_ENV.pairedScopes} ${more}`.trim() } });
    for (const tab of visibleSettingsTabs(false)) {
      act(() => openTo("account"));
      await settled();
      act(() => openTo(tab));
      await act(() => new Promise((done) => setTimeout(done, 150)));
      refused.length = 0;
      wrong.push(...(await pressAll(tab)).map((each) => `[${more}] ${each}`));
      assert.deepEqual(crashes, [], `[${more}] ${tab}`);
      assert.ok((activePanel()?.textContent ?? "").length > 10, `[${more}] the ${tab} tab is empty`);
    }
    used.push(pressed);
    pressed = 0;
  }
  // Each of these permissions turns on controls that a link that only reads does not have.
  for (const count of used.slice(1)) assert.ok(count > used[0]!, `the presses: ${used.join(", ")}`);
  assert.deepEqual(wrong, []);
});
