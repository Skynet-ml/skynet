/*
 * Mounts useEscapeStop in jsdom.
 * use-escape-stop.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { pretendToBeVisual: true });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  Element: dom.window.Element,
  HTMLElement: dom.window.HTMLElement,
  IS_REACT_ACT_ENVIRONMENT: true,
});
const { createRoot } = await import("react-dom/client");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { useEscapeStop } = await import("./use-escape-stop");

after(() => dom.window.close());

function Chat({ stop, hidden }: { stop?: () => void; hidden?: boolean }) {
  const composer = React.useRef<HTMLDivElement>(null);
  useEscapeStop(stop, composer);
  return (
    <main>
      <button type="button" />
      <div className="xterm">
        <i />
      </div>
      <div inert={hidden} ref={composer}>
        <input />
      </div>
    </main>
  );
}

void test("Escape outside the composer stops a running reply, and only then", async () => {
  let stops = 0;
  const stop = () => void (stops += 1);
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  const show = (node: React.ReactNode) => React.act(async () => root.render(node));
  const escape = (selector: string, init: KeyboardEventInit = {}) =>
    document
      .querySelector(selector)!
      .dispatchEvent(
        new dom.window.KeyboardEvent("keydown", {
          key: "Escape",
          bubbles: true,
          cancelable: true,
          ...init,
        }),
      );
  await show(<Chat stop={stop} />);
  escape("input");
  escape(".xterm i");
  escape("button", { repeat: true });
  assert.equal(stops, 0);
  escape("button");
  assert.equal(stops, 1);

  const dialog = document.createElement("div");
  dialog.setAttribute("role", "dialog");
  dialog.setAttribute("data-state", "open");
  document.body.append(dialog);
  escape("button");
  dialog.remove();
  await show(<Chat stop={stop} hidden />);
  escape("button");
  await show(<Chat />);
  escape("button");
  assert.equal(stops, 1);

  // The user's own keys also work in a text field, and then Escape stops nothing.
  await show(<Chat stop={stop} />);
  setKeyRules([{ command: "thread.stop", key: "alt+q" }]);
  escape("button");
  assert.equal(stops, 1);
  escape("input", { key: "q", code: "KeyQ", altKey: true });
  assert.equal(stops, 2);
  setKeyRules(null);
  await React.act(async () => root.unmount());
});
