/*
 * Mounts SlidingRow in jsdom. `npm run test:unit` loads this file with
 * node --test, which only loads .ts; the parent part runs this same file
 * again in a jiti child (SLIDING_ROW_RENDER=1), with the `@/` alias and JSX.
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const here = fileURLToPath(import.meta.url);

if (process.env.SLIDING_ROW_RENDER !== "1") {
  const frontend = path.resolve(path.dirname(here), "../../..");
  void test("SlidingRow render tests pass", () => {
    const result = spawnSync(path.join(frontend, "node_modules/.bin/jiti"), [here], {
      cwd: frontend,
      encoding: "utf8",
      timeout: 120_000,
      env: {
        ...process.env,
        NODE_TEST_CONTEXT: undefined,
        SLIDING_ROW_RENDER: "1",
        JITI_JSX: "1",
        JITI_ALIAS: JSON.stringify({ "@/": `${path.join(frontend, "src")}/` }),
      },
    });
    assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
  });
} else {
  await renderTests();
}

/** Run the jsdom checks; only the jiti child calls this. */
async function renderTests() {
  const React = await import("react");
  const { JSDOM } = await import("jsdom");
  const dom = new JSDOM("<!doctype html><html><body></body></html>");
  Object.assign(globalThis, {
    React,
    window: dom.window,
    document: dom.window.document,
    HTMLElement: dom.window.HTMLElement,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  // jsdom has no layout, so each button gives its own box.
  Object.defineProperty(dom.window.HTMLElement.prototype, "offsetWidth", {
    get(this: HTMLElement) {
      return Number(this.dataset.width ?? 0);
    },
  });
  Object.defineProperty(dom.window.HTMLElement.prototype, "offsetLeft", {
    get(this: HTMLElement) {
      const before = this.previousElementSibling as HTMLElement | null;
      return before ? before.offsetLeft + before.offsetWidth : 0;
    },
  });
  const { act } = React;
  const { createRoot } = await import("react-dom/client");
  const { SlidingRow } = await import("./sliding-row");

  await test("the highlight appears in place, then slides to the active tab", async () => {
    const host = dom.window.document.body.appendChild(dom.window.document.createElement("div"));
    const root = createRoot(host);
    const show = (active: number) =>
      act(() =>
        root.render(
          React.createElement(
            SlidingRow,
            { activeKey: active, pillClassName: "bg-muted", role: "tablist" },
            [40, 90].map((w, i) =>
              React.createElement("button", {
                key: w,
                "data-width": w,
                "data-active": i === active,
              }),
            ),
          ),
        ),
      );
    const pill = () => {
      const el = host.querySelector<HTMLElement>("[data-sliding-highlight]");
      assert.ok(el, "the row draws one highlight");
      return el;
    };
    await show(0);
    assert.equal(pill().style.width, "40px");
    assert.equal(pill().className.includes("transition"), false, "no slide on load");
    await show(1);
    assert.equal(pill().style.width, "90px");
    assert.equal(pill().style.transform, "translate(40px, 0px)");
    assert.equal(pill().className.includes("transition"), true, "it slides on a change");
    await show(-1);
    assert.equal(host.querySelector("[data-sliding-highlight]"), null, "nothing is active");
    await act(() => root.unmount());
  });
}
