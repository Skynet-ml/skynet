import assert from "node:assert/strict";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import { moveByMenuKeys } from "./compact-popover-menu.ts";

const { document } = new JSDOM(
  `<div id="menu" tabindex="-1"><input id="search">
    <button id="open" class="bui-menu-row">Open</button>
    <button id="off" class="bui-menu-row" disabled>Off</button>
    <div><button id="delete" class="bui-menu-row">Delete</button></div>
  </div><button id="outside">Outside</button>`,
).window;
const clicked: string[] = [];
document.addEventListener("click", (e) => clicked.push((e.target as HTMLElement).id));

function press(id: string, key: string, more: object = {}) {
  const target = document.getElementById(id)!;
  target.focus();
  let prevented = false;
  moveByMenuKeys({
    key,
    target,
    currentTarget: document.getElementById("menu"),
    nativeEvent: { isComposing: false },
    preventDefault: () => (prevented = true),
    ...more,
  } as never);
  return prevented ? document.activeElement?.id : null;
}

test("Up, Down, Home and End move between the enabled rows and wrap", () => {
  assert.equal(press("open", "ArrowDown"), "delete");
  assert.equal(press("delete", "ArrowDown"), "open");
  assert.equal(press("open", "ArrowUp"), "delete");
  assert.equal(press("open", "End"), "delete");
  assert.equal(press("delete", "Home"), "open");
  assert.equal(press("menu", "ArrowDown"), "open");
  assert.equal(press("menu", "ArrowUp"), "delete");
});

test("the search field, shortcuts and elements outside the menu keep their keys", () => {
  assert.equal(press("search", "ArrowDown"), null);
  assert.equal(press("open", "ArrowDown", { metaKey: true }), null);
  assert.equal(press("outside", "ArrowDown"), null);
});

test("moving never runs a row", () => assert.deepEqual(clicked, []));
