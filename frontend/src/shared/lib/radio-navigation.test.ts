import assert from "node:assert/strict";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import { moveByArrowKeys, radioNavigationIndex } from "./radio-navigation.ts";

test("radio arrow navigation follows reading direction and wraps without trapping Tab", () => {
  assert.equal(radioNavigationIndex("ArrowRight", 0, 3, false), 1);
  assert.equal(radioNavigationIndex("ArrowRight", 0, 3, true), 2);
  assert.equal(radioNavigationIndex("ArrowDown", 2, 3, true), 0);
  assert.equal(radioNavigationIndex("Home", 2, 3, false), 0);
  assert.equal(radioNavigationIndex("End", 0, 3, true), 2);
  assert.equal(radioNavigationIndex("Tab", 0, 3, false), null);
});

/** A group of three items; the clicks land in ``clicked`` as in a real ``onClick``. */
function group(role: "tab" | "radio", dir: "ltr" | "rtl" = "ltr") {
  const list = role === "tab" ? "tablist" : "radiogroup";
  const dom = new JSDOM(
    `<div role="${list}" style="direction:${dir}">${["a", "b", "c"]
      .map((id) => `<button id="${id}" role="${role}">${id}</button>`)
      .join("")}<input id="amount"><button id="buy">Buy</button></div>`,
  );
  const { document } = dom.window;
  globalThis.getComputedStyle = dom.window.getComputedStyle.bind(dom.window);
  const clicked: string[] = [];
  document.addEventListener("click", (e) => clicked.push((e.target as HTMLElement).id));
  const press = (id: string, key: string, more: object = {}, native: object = {}) => {
    let prevented = false;
    const target = document.getElementById(id)!;
    target.focus();
    moveByArrowKeys({
      key,
      target,
      currentTarget: target.parentElement,
      nativeEvent: { isComposing: false, ...native },
      preventDefault: () => (prevented = true),
      ...more,
    } as never);
    return { on: document.activeElement?.id, prevented };
  };
  return { document, clicked, press };
}

test("an arrow moves the focus and the choice, mirrored in right-to-left", () => {
  const ltr = group("radio");
  assert.deepEqual(ltr.press("a", "ArrowRight"), { on: "b", prevented: true });
  assert.deepEqual(ltr.press("a", "ArrowLeft"), { on: "c", prevented: true });
  assert.deepEqual(ltr.press("a", "End"), { on: "c", prevented: true });
  assert.deepEqual(ltr.clicked, ["b", "c", "c"]);
  assert.equal(group("radio", "rtl").press("a", "ArrowLeft").on, "b");
});

test("the arrows skip a disabled item, and Up and Down leave a row of tabs alone", () => {
  const tabs = group("tab");
  tabs.document.getElementById("b")!.setAttribute("disabled", "");
  assert.equal(tabs.press("a", "ArrowRight").on, "c");
  assert.deepEqual(tabs.press("a", "ArrowDown"), { on: "a", prevented: false });
});

test("text fields, other buttons, shortcuts and text composition keep their keys", () => {
  const { press, clicked } = group("radio");
  assert.equal(press("amount", "ArrowRight").prevented, false);
  assert.equal(press("buy", "ArrowRight").prevented, false);
  assert.equal(press("a", "ArrowRight", { altKey: true }).prevented, false);
  assert.equal(press("a", "ArrowRight", {}, { isComposing: true }).prevented, false);
  assert.deepEqual(clicked, []);
});
