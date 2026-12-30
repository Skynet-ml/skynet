import assert from "node:assert/strict";
import { test } from "node:test";
import { chosenFirst } from "./desktop-editors.ts";

const editors = ["vscode", "zed", "pycharm"].map((id) => ({ id, label: id }));
const order = (chosen: string | null) => chosenFirst({ editors, chosen }).map(({ id }) => id);

test("the last choice comes first and the others keep their order", () => {
  assert.deepEqual(order("pycharm"), ["pycharm", "vscode", "zed"]);
});

test("no choice, or an editor that is gone, keeps the list", () => {
  assert.deepEqual(order(null), ["vscode", "zed", "pycharm"]);
  assert.deepEqual(order("gone"), ["vscode", "zed", "pycharm"]);
});
