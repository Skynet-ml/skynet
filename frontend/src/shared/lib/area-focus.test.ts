import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { JSDOM } from "jsdom";
import { moveAreaFocus } from "./area-focus.ts";

const dom = new JSDOM("<!doctype html><body></body>");
Object.assign(globalThis, {
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
});
// jsdom has no layout: everything takes room except what the test marks as clipped away.
dom.window.Element.prototype.getClientRects = function (this: Element) {
  const size = this.closest("[data-clipped]") ? 0 : 10;
  return [{ width: size, height: size }] as unknown as DOMRectList;
};
afterEach(() => document.body.replaceChildren());

const focused = () => document.activeElement?.id;
const moves = (...steps: Array<1 | -1>) =>
  steps.map((step) => {
    moveAreaFocus(step);
    return focused();
  });

const CHAT = `<main id="page" data-workspace-area="20"><button id="other"></button>
  <div data-workspace-area="30"><button id="menu"></button><textarea id="composer"></textarea></div>
  <div data-workspace-area="40"><button id="tab"></button><button id="shown" aria-current="true"></button></div>
</main><div data-workspace-area="10"><button id="new"></button><a id="chat" href="#" aria-current="page"></a></div>`;

void test("F6 goes sidebar, chat, pane and round, and Shift+F6 goes back", () => {
  document.body.innerHTML = CHAT;
  assert.deepEqual(moves(1, 1, 1, 1), ["chat", "composer", "shown", "chat"]);
  assert.deepEqual(moves(-1, -1), ["shown", "composer"]);
});

void test("an area gets the focus back on the control that had it", () => {
  document.body.innerHTML = CHAT;
  document.getElementById("menu")!.focus();
  assert.deepEqual(moves(1, -1), ["shown", "menu"]);
  document.getElementById("menu")!.remove();
  assert.deepEqual(moves(1, 1), ["chat", "composer"]);
});

void test("a closed pane and a hidden sidebar are no stops, and nothing opens them", () => {
  document.body.innerHTML = CHAT;
  document.querySelector("[data-workspace-area='40']")!.setAttribute("data-clipped", "");
  document.querySelector("[data-workspace-area='10']")!.setAttribute("aria-hidden", "true");
  const before = document.body.innerHTML;
  assert.deepEqual(moves(1, 1), ["composer", "composer"]);
  assert.equal(document.body.innerHTML, before);
});

void test("a page without a chat is an area, also when it holds no control", () => {
  document.body.innerHTML = `<main id="page" data-workspace-area="20">text</main>
    <div data-workspace-area="10"><button id="new"></button></div>`;
  assert.deepEqual(moves(1, 1), ["new", "page"]);
});

void test("an open dialog keeps the focus", () => {
  document.body.innerHTML = `${CHAT}<div role="alertdialog" data-state="open"><button id="ok"></button></div>`;
  document.getElementById("ok")!.focus();
  assert.deepEqual(moves(1), ["ok"]);
});
