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
const { fetch, refused } = pairedFetch((call) => {
  // Without the engine, the app itself keeps where the chats of a project start.
  if (call === "GET /local/engine/status") return { state: "off", message: null };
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
const { WorktreeSettings } = await import("./WorktreeSettings");
const { msg } = await import("@/shared/lib/messages");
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
  }
}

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
