/*
 * Mounts the setup at its "projects" stop in jsdom, over fake routes.
 * intake-host.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The list's skeleton imports a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/chat",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLIFrameElement: dom.window.HTMLIFrameElement,
  Element: dom.window.Element,
  SVGElement: dom.window.SVGElement,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
  // next-auth's channel keeps the process alive after the last test.
  BroadcastChannel: undefined,
  // The tooltips measure their trigger; jsdom has no ResizeObserver.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The provider icons read a media query on import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "http://api.test",
  appVersion: "0",
  localMode: true,
};

process.env.NEXT_PUBLIC_FEATURE_GENERALIST_AGENT = "1";

const { createRoot } = await import("react-dom/client");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { PathnameContext, SearchParamsContext } = await import(
  "next/dist/shared/lib/hooks-client-context.shared-runtime"
);
const { SettingsModalProvider, UserPrefsProvider } = await import("@/features/settings");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { LocaleProvider, SessionProvider, ThemeProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { ExperienceProvider } = await import("../providers/experience-provider");
const { emptyDraft, readIntakeDraft, writeIntakeDraft } = await import("../lib/intake");
const { IntakeHost } = await import("./IntakeHost");

after(() => dom.window.close());

const router = { push() {}, replace() {}, refresh() {}, prefetch() {}, back() {}, forward() {} };
const project = {
  id: "folder:/work/app",
  driver: "claudeAgent",
  title: "app",
  folder: "/work/app",
  updatedAt: new Date(Date.now() - 86_400_000).toISOString(),
  chats: 4,
  git: true,
  known: false,
};

/** Mount the setup of a new account at its "projects" stop, with the chat engine in the given state. */
async function mount(state: "ready" | "off", fails = false) {
  localStorage.clear();
  writeIntakeDraft({ ...emptyDraft(), answered: ["language"], stop: "projects" });
  const asked: string[] = [];
  globalThis.fetch = async (input) => {
    const { pathname } = new URL(String(input), "http://api.test");
    asked.push(pathname);
    if (pathname.endsWith("/account/experience"))
      return Response.json({ level: null, intake_completed: false, intake: null });
    if (pathname.endsWith("/local/engine/status") && fails) return new Response(null, { status: 502 });
    if (pathname.endsWith("/local/engine/status")) return Response.json({ state, message: null });
    if (pathname.endsWith("/v1/import/scan")) return Response.json({ result: [project] });
    throw new TypeError("offline");
  };
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <AppRouterContext.Provider value={router as never}>
        <PathnameContext.Provider value="/chat">
          <SearchParamsContext.Provider value={new URLSearchParams() as never}>
            <SessionProvider
              session={{ user: { name: "Test User", email: "t@example.test" }, expires: "2099-01-01" }}
              refetchOnWindowFocus={false}
            >
              <UserPrefsProvider>
                <LocaleProvider initialLocale="en">
                  <ThemeProvider>
                    <TooltipProvider>
                      <ExperienceProvider>
                        <SettingsModalProvider>
                          <IntakeHost />
                        </SettingsModalProvider>
                      </ExperienceProvider>
                    </TooltipProvider>
                  </ThemeProvider>
                </LocaleProvider>
              </UserPrefsProvider>
            </SessionProvider>
          </SearchParamsContext.Provider>
        </PathnameContext.Provider>
      </AppRouterContext.Provider>,
    ),
  );
  await React.act(async () => new Promise((resolve) => setTimeout(resolve, 300)));
  return {
    asked,
    answer: () => void (fails = false),
    text: () => document.body.textContent ?? "",
    boxes: () => [...document.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')],
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void test("the setup of a new account stops at the projects, with the import list in the stop", async () => {
  const view = await mount("ready");
  assert.ok(view.text().includes(msg("experience.setup.projects.title")), "the projects stop shows");
  assert.match(view.text(), /app/);
  assert.deepEqual(view.boxes().map((box) => box.checked), [true]);
  assert.equal(readIntakeDraft()?.stop, "projects");
  await view.unmount();
});

void test("without the chat engine the setup has no projects stop", async () => {
  const view = await mount("off");
  assert.ok(!view.text().includes(msg("experience.setup.projects.title")));
  assert.equal(view.boxes().length, 0);
  const stop = readIntakeDraft()?.stop;
  assert.ok(stop && stop !== "projects", "the setup shows another stop");
  await view.unmount();
});

void test("a failed read of the engine state is asked again", async () => {
  // The page knows an engine that runs before the read fails.
  await (await mount("ready")).unmount();
  const view = await mount("off", true);
  assert.ok(view.text().includes(msg("experience.setup.projects.title")));
  view.answer();
  await React.act(async () => new Promise((resolve) => setTimeout(resolve, 2_200)));
  assert.ok(!view.text().includes(msg("experience.setup.projects.title")));
  await view.unmount();
});
