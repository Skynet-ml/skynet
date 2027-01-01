import assert from "node:assert/strict";
import { afterEach, it } from "node:test";

import { JSDOM } from "jsdom";
import * as React from "react";

const dom = new JSDOM("<!doctype html><body></body>", { url: "http://127.0.0.1:4000/" });
for (const [name, value] of Object.entries({
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  HTMLElement: dom.window.HTMLElement,
  Node: dom.window.Node,
  DocumentFragment: dom.window.DocumentFragment,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (run: () => void) => setTimeout(run, 0),
  cancelAnimationFrame: clearTimeout,
  Event: dom.window.Event,
  IS_REACT_ACT_ENVIRONMENT: true,
  React,
})) {
  Object.defineProperty(globalThis, name, { configurable: true, value });
}

const { createRoot } = await import("react-dom/client");
const { act } = React;
const { ChatAnnouncer } = await import("./ChatAnnouncer");
const { chatMoment } = await import("../lib/chat-moment");
const { AccessibilityRows } = await import("./AccessibilityRows");
const { setDevicePrefs, useDevicePrefs } = await import("@/shared/lib/device-prefs");
const { useBroadcastCover } = await import("@/features/broadcast-mode");

let unmount = () => {};
afterEach(() => unmount());

function render(element: React.ReactElement) {
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  act(() => root.render(element));
  unmount = () => {
    act(() => root.unmount());
    host.remove();
  };
  const find = (selector: string) => {
    const found = host.querySelector<HTMLElement>(selector);
    assert.ok(found, selector);
    return found;
  };
  return {
    rerender: (next: React.ReactElement) => act(() => root.render(next)),
    getByTestId: (id: string) => find(`[data-testid="${id}"]`),
    getByRole: (role: string) => find(`[role="${role}"]`),
  };
}

const turn = (over: Record<string, unknown>) =>
  chatMoment({
    chat: "1",
    status: "streaming",
    approval: null,
    input: null,
    messages: [],
    stepLabel: (call) => call.tool,
    ...over,
  });

void it("puts the chat's news in a live region that was there before", () => {
  const view = render(<ChatAnnouncer moment={turn({ status: "idle" })} />);
  const region = view.getByTestId("chat-announcer");
  assert.equal(region.getAttribute("aria-live"), "polite");
  assert.equal(region.textContent, "");
  view.rerender(<ChatAnnouncer moment={turn({})} />);
  const working = region.textContent;
  assert.ok(working);
  view.rerender(<ChatAnnouncer moment={turn({ approval: "a1" })} />);
  const first = region.textContent;
  assert.notEqual(first, working);
  view.rerender(<ChatAnnouncer moment={turn({ approval: "a2" })} />);
  assert.equal(region.textContent, `${first}\u00A0`);
});

void it("reads a message of the agent only after a later step makes it whole", () => {
  act(() => setDevicePrefs({ announcements: "messages" }));
  const message = (toolCalls: unknown[]) => [
    { role: "assistant", content: "", narration: [{ text: "I look now", toolsBefore: 0 }], toolCalls },
  ];
  const view = render(<ChatAnnouncer moment={turn({})} />);
  const region = view.getByTestId("chat-announcer");
  view.rerender(<ChatAnnouncer moment={turn({ messages: message([]) })} />);
  assert.equal(region.textContent, "");
  view.rerender(
    <ChatAnnouncer
      moment={turn({ messages: message([{ id: "c", tool: "read", status: "running" }]) })}
    />,
  );
  assert.equal(region.textContent, "I look now");
});

void it("a turn without stats at its end was stopped, not done", () => {
  const messages = [{ role: "assistant", content: "x" }];
  assert.equal(turn({ status: "idle", messages }).state, "stopped");
  assert.equal(turn({ status: "done", messages }).state, "done");
  assert.equal(turn({ status: "error", messages }).state, "failed");
});

void it("the rows show and change the stored choice", () => {
  function Rows() {
    return <AccessibilityRows settings={useDevicePrefs()} onChange={setDevicePrefs} />;
  }
  act(() => setDevicePrefs({ statusInWindowTitle: false }));
  const view = render(<Rows />);
  act(() => view.getByRole("switch").click());
  assert.equal(view.getByRole("switch").getAttribute("aria-checked"), "true");
  assert.match(localStorage.getItem("skynet.device-prefs") ?? JSON.stringify(localStorage), /statusInWindowTitle/);
});

void it("covers private text as whole blocks when the browser cannot paint over a part", async () => {
  Object.assign(window, { __APP_ENV__: { localMode: true } });
  Object.assign(dom.window.Document.prototype, { adoptedStyleSheets: [] });
  Object.assign(dom.window, {
    CSSStyleSheet: class {
      replaceSync() {}
    },
  });
  function Page() {
    useBroadcastCover(document);
    return (
      <>
        <p data-testid="private">{"write to dana@example.com"}</p>
        <p data-testid="plain">{"hello"}</p>
      </>
    );
  }
  const view = render(<Page />);
  const covered = () => view.getByTestId("private").hasAttribute("data-private-block");
  assert.equal(covered(), false);
  act(() => setDevicePrefs({ coverPrivate: true }));
  assert.equal(covered(), true);
  assert.equal(view.getByTestId("plain").hasAttribute("data-private-block"), false);
  view.getByTestId("plain").textContent = "call 10.20.30.40";
  await new Promise((done) => setTimeout(done, 0));
  assert.equal(view.getByTestId("plain").hasAttribute("data-private-block"), true);
  act(() => setDevicePrefs({ coverPrivate: false }));
  assert.equal(covered(), false);
});
