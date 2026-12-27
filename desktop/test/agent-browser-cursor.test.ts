import { createRequire } from "node:module";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";

import { CURSOR_SCRIPT } from "../src/main/agent-browser-cursor";
import { PAGE_SCRIPT } from "../src/main/agent-browser-page";

// The desktop package has no DOM of its own, so the page script runs in the web app's jsdom.
const { JSDOM } = createRequire(path.resolve(__dirname, "../../frontend/package.json"))("jsdom") as {
  JSDOM: new (html: string, options: object) => { window: Window & typeof globalThis };
};

interface Cursor {
  move(target: unknown, last?: unknown): { x: number; y: number; ms: number } | null;
  press(): void;
  fade(): void;
}

function open(html: string, reduced = false) {
  const { window } = new JSDOM(html, { runScripts: "outside-only", pretendToBeVisual: true });
  const animate = vi.fn();
  // jsdom has no layout, no top layer and no animations.
  Object.assign(window.Element.prototype, {
    scrollIntoView: () => undefined,
    getBoundingClientRect: () => ({ left: 100, top: 40, right: 200, bottom: 60, width: 100, height: 20 }),
    animate,
    getAnimations: () => [],
    showPopover: () => undefined,
    hidePopover: () => undefined,
  });
  const matches = window.Element.prototype.matches;
  window.Element.prototype.matches = function (this: Element, selector: string) {
    return selector !== ":popover-open" && matches.call(this, selector);
  } as typeof matches;
  window.matchMedia = (() => ({ matches: reduced })) as never;
  window.eval(PAGE_SCRIPT);
  window.eval(CURSOR_SCRIPT);
  const { __skynetPage: page, __skynetCursor: cursor } = window as unknown as {
    __skynetPage: { snapshot(o: object): { text: string }; find(q: string): string[]; text(max: number): { text: string } };
    __skynetCursor: Cursor;
  };
  const host = () => window.document.querySelector("html > div");
  return { window, page, cursor, host, animate };
}

describe("cursor script", () => {
  it("is absent from the page tree, the search and the page text, and closed to the page", () => {
    const { page, cursor, host } = open("<body><button>Go</button></body>");
    const read = () => [page.snapshot({ depth: 50, filter: "all", maxChars: 50_000 }).text, page.find(""), page.text(1000).text];
    const before = read();
    expect(cursor.move({ x: 5, y: 6 })).toMatchObject({ x: 5, y: 6 });
    expect(host()).not.toBeNull();
    expect(host()?.shadowRoot).toBeNull();
    expect(read()).toEqual(before);
  });

  it("finds an element by its reference and the field that has the focus", () => {
    const { window, page, cursor } = open('<body><input aria-label="Name"></body>');
    const ref = /ref_\d+/.exec(page.find("Name")[0])?.[0];
    expect(cursor.move("focus")).toBeNull();
    expect(cursor.move({ ref: "ref_99" })).toBeNull();
    expect(cursor.move({ ref })).toMatchObject({ x: 150, y: 50 });
    cursor.move({ x: 110, y: 45 });
    window.document.querySelector("input")?.focus();
    // The cursor is on the field already, so it stays.
    expect(cursor.move("focus")).toEqual({ x: 110, y: 45, ms: 0 });
  });

  it("glides for 150 to 250 ms, and not at all with reduced motion", () => {
    const { cursor } = open("<body></body>");
    for (const [x, last] of [[20, { x: 10, y: 0 }], [5000, null]] as const) {
      const ms = cursor.move({ x, y: 0 }, last)?.ms;
      expect(ms).toBeGreaterThanOrEqual(150);
      expect(ms).toBeLessThanOrEqual(250);
    }
    const calm = open("<body></body>", true);
    expect(calm.cursor.move({ x: 900, y: 900 })?.ms).toBe(0);
    expect(calm.animate).not.toHaveBeenCalled();
  });

  it("leaves the page after the fade and when the page goes away, and a new action draws it again", async () => {
    const { window, cursor, host } = open("<body></body>");
    cursor.move({ x: 5, y: 5 });
    cursor.fade();
    await vi.waitFor(() => expect(host()).toBeNull());
    cursor.move({ x: 5, y: 5 });
    expect(host()).not.toBeNull();
    window.dispatchEvent(new window.Event("pagehide"));
    expect(host()).toBeNull();
  });
});
