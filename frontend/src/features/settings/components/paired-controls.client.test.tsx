/*
 * Settings that a browser with a pairing link shows, each with a link that has only a part of the permissions.
 * A control is on only when the link may make its own call. paired-controls.render.test.ts runs this file through jiti.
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

const FOLDER = "/work/app";
/** The answers of the engine by `group/method`, where a test needs its own. */
let engine: Record<string, unknown> = {};
const { fetch, refused } = pairedFetch((call) => {
  // Without the engine, the app itself keeps where the chats of a project start.
  if (call === "GET /local/engine/status")
    return { state: Object.keys(engine).length ? "ready" : "off", message: null };
  const method = call.split("/v1/")[1];
  if (method && method in engine) return { result: engine[method] };
  if (call === "GET /local/host-cli/providers")
    return {
      providers: [
        {
          id: "claude-code",
          name: "Claude Code",
          label: "Claude Code",
          kind: "cli",
          installed: true,
          enabled: true,
          detected: true,
        },
      ],
    };
  if (call === "GET /local/host-cli/models") return { models: [{ value: "claude-code/opus", label: "Opus" }] };
  if (call === "GET /local/host-cli/accounts") return { accounts: {}, chat: {} };
  if (call === "GET /local/host-cli/providers/claude-code/settings")
    return {
      provider_id: "claude-code",
      program: null,
      found_program: null,
      env: [{ name: "REGION", value: null }],
      fields: [{ key: "customModels", value: [] }],
    };
  if (call === "GET /local/worktrees/settings") return { default_env_mode: "local" };
  if (call === "GET /local/worktrees/project") return { default_env_mode: null, setup_command: null };
  if (call === "GET /agent/conversations")
    return [{ id: "c1", title: "One", workspace: { repo_provider: "local", repo_path: FOLDER }, updated_at: "2026-12-01T00:00:00Z" }];
  if (call.endsWith("/providers/modelServers"))
    return { result: [{ id: "anthropic", protocols: ["messages"], required: false, current: { protocol: "messages", address: "https://one.test" } }] };
  if (/^POST \/local\/engine\/v1\/.*\/watch/.test(call))
    return new Response('{"type":"error","error":{"code":"not_in_this_test","message":""}}\n');
  return { result: null };
});
globalThis.fetch = fetch;

registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css") ? { format: "module", source: "", shortCircuit: true } : next(url, context),
});

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { SettingsModalProvider } = await import("../hooks/use-settings-modal");
const { SpeechModelList } = await import("@/features/voice-input/components/SpeechModelList");
const { AgentModelServers } = await import("@/features/local-runtime/components/AgentModelServers");
const { CliSettingsTab } = await import("@/features/local-runtime/components/CliSettingsTab");
const { ProjectRulesSection } = await import("@/features/text-generation/components/ProjectRulesSection");
const { SourceControlSection } = await import("@/features/connectors/components/SourceControlSection");
const { DictationSourceSettings } = await import("@/features/voice-input");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { WorktreeSettings } = await import("./WorktreeSettings");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { act } = React;

after(() => {
  dom.window.dispatchEvent(new dom.window.Event("pagehide"));
  dom.window.close();
});

const settled = () => act(() => new Promise((done) => setTimeout(done, 60)));

/** Shows one part of the settings to a link that reads and has `more`, and removes it after the check. */
async function shown(more: string, view: React.ReactNode, check: (host: HTMLElement) => Promise<void> | void) {
  Object.assign(dom.window, { __APP_ENV__: { ...READ_ONLY_ENV, pairedScopes: `${READ_ONLY_ENV.pairedScopes} ${more}`.trim() } });
  refused.length = 0;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  act(() =>
    root.render(
      <TooltipProvider>
        <SettingsModalProvider>{view}</SettingsModalProvider>
      </TooltipProvider>,
    ),
  );
  await settled();
  try {
    await check(host);
    assert.deepEqual(refused, [], more);
  } finally {
    act(() => root.unmount());
    host.remove();
    engine = {};
  }
}

/** The control with this name, in the page or in a dialog. */
const control = (name: string) =>
  [...document.querySelectorAll<HTMLElement>("button, [role=switch], input")].find((each) =>
    [
      each.getAttribute("aria-label"),
      each.textContent,
      document.getElementById(each.getAttribute("aria-labelledby") ?? "")?.textContent,
    ].includes(name),
  );
/** Whether a person can use the control. A control that does not show cannot be used. */
const usable = (name: string) => control(name)?.matches(":enabled") ?? false;

for (const group of ["speech", "readAloud"] as const)
  void test(`a ${group} model is downloaded only with the permission to change settings`, async () => {
    const model = (id: string, state: string, active = false) => ({ id, name: id, active, recommended: true, download: { state, size: 10 } }) as never;
    for (const [more, may] of [["", false], ["orchestration:operate", false], ["settings:write", true]] as const)
      await shown(
        more,
        <SpeechModelList
          group={group}
          source="models.test"
          models={[model("new", "downloadable"), model("kept", "installed")]}
          reload={async () => {}}
        />,
        (host) => {
          for (const key of ["download", "use", "remove"] as const) {
            const button = [...host.querySelectorAll("button")].find((each) =>
              (each.getAttribute("aria-label") ?? each.textContent ?? "").startsWith(msg(`speech.models.${key}`)),
            );
            assert.ok(button, key);
            assert.equal(button.matches(":enabled"), may, `${key} with "${more}"`);
          }
        },
      );
  });

void test("a model server is changed only with the permissions of its save", async () => {
  for (const [more, may] of [
    ["orchestration:operate", false],
    ["orchestration:operate providers:manage", false],
    ["orchestration:operate providers:manage terminal:operate", true],
  ] as const)
    await shown(more, <AgentModelServers account="claudeAgent" />, async (host) => {
      act(() => host.querySelector("button")!.click());
      await settled();
      const controls = [...host.querySelectorAll("form :is(button, input, textarea)")].filter((each) => !each.matches("[aria-hidden=true]"));
      assert.ok(controls.length >= 5, `${controls.length} controls`);
      assert.deepEqual([...new Set(controls.map((each) => each.matches(":enabled")))], [may], more);
    });
});

void test("without engine rules, the place of a project's chats needs all permissions of the app's own save", async () => {
  for (const [more, may] of [
    ["settings:write orchestration:operate", false],
    ["settings:write orchestration:operate terminal:operate", true],
  ] as const)
    await shown(more, <WorktreeSettings />, (host) => {
      const place = [...host.querySelectorAll("button")].filter(
        (each) => each.getAttribute("aria-label") === msg("settings.worktrees.default"),
      );
      // The row of the project comes after the row of all projects.
      assert.ok(place.length > 0, host.textContent ?? "");
      assert.equal(place.at(-1)!.matches(":enabled"), may, more);
      const project = [...host.querySelectorAll("button")].find(
        (each) => each.getAttribute("aria-label") === msg("settings.worktrees.project"),
      );
      assert.ok(project && project.compareDocumentPosition(place.at(-1)!) & Node.DOCUMENT_POSITION_FOLLOWING);
    });
});

void test("the model of a project needs only the permission to change settings, and its rules need more", async () => {
  const model = { account: "claudeAgent", model: "opus" };
  for (const [more, mayModel, mayRules] of [
    ["orchestration:operate", false, false],
    ["settings:write", true, false],
    ["settings:write orchestration:operate", true, true],
  ] as const) {
    engine = {
      "models/listClis": [
        {
          id: "claudeAgent",
          kind: "claudeAgent",
          account: "claudeAgent",
          models: [{ id: "opus", name: "Opus" }],
        },
      ],
      "models/preferences": { favorites: [], defaultModel: null, fallbackModel: null },
      "textGeneration/get": {
        model,
        choices: [{ account: "claudeAgent", models: ["opus"] }],
        rules: {},
      },
      "textGeneration/generators": [],
      "projects/defaultModel": model,
      "projects/repositories": [],
      "projects/suggestedRepositories": [],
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
          textModel: model,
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
    };
    await shown(more, <ProjectRulesSection />, (host) => {
      assert.ok(control(msg("chat_models.project")), host.textContent ?? "");
      assert.ok(control(msg("settings.chat.continue")));
      assert.equal(usable(msg("chat_models.project")), mayModel, `the model with "${more}"`);
      assert.equal(usable(msg("settings.chat.continue")), mayRules, `a rule with "${more}"`);
    });
  }
});

void test("the default model of a CLI needs only the permission to change settings, and its list needs more", async () => {
  for (const [more, mayDefault, mayList] of [
    ["providers:manage terminal:operate", false, false],
    ["settings:write", true, false],
    ["settings:write providers:manage terminal:operate", true, true],
  ] as const) {
    engine = {
      "models/listClis": [],
      "models/preferences": { favorites: [], defaultModel: null, fallbackModel: null },
      "providers/list": [],
    };
    await shown(more, <CliSettingsTab />, async () => {
      act(() => control(msg("cli_models.settings.title"))?.click());
      await settled();
      assert.equal(
        usable(formatMsg("cli_models.settings.make_default", { name: "Opus" })),
        mayDefault,
        `the default with "${more}"`,
      );
      for (const key of ["favorite", "show"] as const)
        assert.equal(
          usable(formatMsg(`cli_models.settings.${key}`, { name: "Opus" })),
          mayList,
          `${key} with "${more}"`,
        );
      assert.equal(usable(msg("cli_models.settings.model_id")), mayList, `a typed model with "${more}"`);
      assert.equal(usable(msg("cli_settings.advanced")), mayList, `the other settings with "${more}"`);
    });
  }
});

void test("the app sign-in of a Git service needs only the permission to change settings, and a token needs more", async () => {
  const service = (kind: string, app: object | null) => ({
    kind,
    label: kind,
    available: true,
    version: null,
    signedIn: null,
    accounts: [],
    offered: true,
    choices: [],
    login: {
      app,
      perHost: null,
      fields: [{ key: "token", secret: true, saved: true, text: null, reference: null }],
    },
  });
  for (const [more, mayApp, mayToken] of [
    ["providers:manage", false, false],
    ["settings:write", true, false],
    ["settings:write providers:manage", true, true],
  ] as const) {
    engine = {
      "sourceControl/discover": {
        tools: [],
        hosts: [service("github", { host: "github.com", signedIn: false }), service("gitlab", null)],
      },
      "sourceControl/mergeMethod": { general: null, own: null },
      "sourceControl/startAppSignIn": {
        code: "AB-12",
        url: "https://github.test/device",
        expiresAt: 0,
      },
    };
    const open = (name: string) => formatMsg("host_login.title", { service: name });
    await shown(more, <SourceControlSection />, async (host) => {
      assert.ok(control(open("github")), host.textContent ?? "");
      assert.equal(usable(open("github")), mayApp, `GitHub with "${more}"`);
      assert.equal(usable(open("gitlab")), mayToken, `GitLab with "${more}"`);
      if (!mayApp) return;
      act(() => control(open("github"))!.click());
      await settled();
      assert.equal(
        usable(formatMsg("host_login.remove", { name: msg("host_login.field_token") })),
        mayToken,
        `a saved token with "${more}"`,
      );
      assert.ok(usable(msg("host_login.app_sign_in")), `the app sign-in with "${more}"`);
      act(() => control(msg("host_login.app_sign_in"))!.click());
      await settled();
      assert.ok(document.body.textContent?.includes("AB-12"));
    });
  }
});

void test("dictation with the engine shows without the permission for the keys of the companies", async () => {
  for (const [more, source, text] of [
    ["", "engine", null],
    ["orchestration:operate", "engine", "Model one"],
    ["orchestration:operate", "", msg("speech.source")],
    ["orchestration:operate", "openai", msg("speech.source")],
    ["settings:write", "openai", msg("speech.key.save")],
  ] as const) {
    setDevicePrefs({ dictationSource: source });
    engine = {
      "speech/keys": { openai: false, xai: false, openrouter: false, elevenlabs: false },
      "speech/engine": {
        kind: "ready",
        acceleration: "auto",
        devices: [],
        keepLoaded: "min_5",
        models: [
          {
            id: "one",
            name: "Model one",
            languages: ["en"],
            recommended: true,
            live: false,
            translates: false,
            active: false,
            state: "downloadable",
            size: 1,
            downloaded: null,
            linkedFrom: null,
            failed: false,
          },
        ],
      },
    };
    await shown(more, <DictationSourceSettings />, (host) => {
      if (text) assert.ok(host.textContent?.includes(text), `"${more}" ${source}: ${host.textContent}`);
      else assert.equal(host.textContent, "");
      if (!more.includes("settings:write")) assert.ok(!host.textContent?.includes(msg("speech.key.save")));
    });
  }
  setDevicePrefs({ dictationSource: "" });
});

void test("a saved source stays in its select without its permission", async () => {
  const { ReadAloudSettings } = await import("@/features/read-aloud/components/ReadAloudSettings");
  const { READ_ALOUD_DEFAULTS } = await import("@/features/read-aloud/reader");
  const readAloud = (source: "engine" | "xai") => (
    <ReadAloudSettings
      settings={{ ...READ_ALOUD_DEFAULTS, enabled: true, source }}
      voices={[]}
      sampling={false}
      onChange={() => {}}
      onSample={() => {}}
    />
  );
  setDevicePrefs({ dictationSource: "openai" });
  for (const [more, view, name] of [
    ["orchestration:operate", <DictationSourceSettings key="dictation" />, "OpenAI"],
    ["", readAloud("engine"), msg("speech.source.engine")],
    ["", readAloud("xai"), "xAI"],
  ] as const) {
    await shown(more, view, (host) => {
      const names = [...host.querySelectorAll('[role="combobox"]')].map((each) => each.textContent);
      assert.ok(names.includes(name), `${name}: ${names.join(" | ")}`);
    });
  }
  setDevicePrefs({ dictationSource: "" });
});
