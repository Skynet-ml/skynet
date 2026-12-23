/** Tests for the view rules of the to-do list card. */

import assert from "node:assert/strict";
import test from "node:test";

import type { TodoStep } from "@/shared/ui/agent/types";

import {
  todoAllDone,
  todoCounterStep,
  todoCurrentIndex,
  todoFoldCount,
  todoRailFill,
  todoRowState,
  todoTitle,
  todoWindow,
} from "./todo-view.ts";

const done = (step: string): TodoStep => ({ step, status: "completed" });
const running = (step: string, activeForm?: string): TodoStep => ({
  step,
  status: "in_progress",
  activeForm,
});
const waiting = (step: string): TodoStep => ({ step, status: "pending" });

test("a running step shows its activeForm; other steps show their imperative text", () => {
  assert.equal(todoTitle(running("Run tests", "Running tests")), "Running tests");
  assert.equal(todoTitle(running("Run tests")), "Run tests");
  assert.equal(todoTitle({ ...done("Run tests"), activeForm: "Running tests" }), "Run tests");
});

test("the counter shows the running step's place, else the completed count", () => {
  const steps = [done("a"), done("b"), running("c"), waiting("d")];
  assert.equal(todoCurrentIndex(steps), 2);
  assert.equal(todoCounterStep(steps), 3);
  assert.equal(todoCounterStep([done("a"), waiting("b")]), 1);
  assert.equal(todoCounterStep([done("a"), done("b")]), 2);
});

test("all done needs at least one step, and every step completed", () => {
  assert.equal(todoAllDone([]), false);
  assert.equal(todoAllDone([done("a"), done("b")]), true);
  assert.equal(todoAllDone([done("a"), running("b")]), false);
});

test("leading completed steps fold, and the last two of them stay visible", () => {
  assert.equal(todoFoldCount([done("a"), done("b"), running("c")]), 0);
  assert.equal(todoFoldCount([done("a"), done("b"), done("c"), done("d"), running("e")]), 2);
  assert.equal(todoFoldCount([done("a"), waiting("b"), done("c"), done("d"), done("e")]), 0);
  assert.equal(todoFoldCount([]), 0);
});

test("the rail fills completed rows whole and the running row to its knob", () => {
  assert.deepEqual(todoRailFill([done("a"), running("b"), waiting("c")]), [
    "whole",
    "toKnob",
    "none",
  ]);
});

test("a step left in progress reads as stopped once the turn ends", () => {
  assert.equal(todoRowState(running("a"), true), "in_progress");
  assert.equal(todoRowState(running("a"), false), "stopped");
  assert.equal(todoRowState(done("a"), false), "completed");
  assert.equal(todoRowState(waiting("a"), true), "pending");
});

test("a plan of 12 steps or fewer shows every step", () => {
  const steps = [done("a"), running("b"), waiting("c")];
  assert.deepEqual(todoWindow(steps), { start: 0, visible: steps, hiddenBefore: 0, openAfter: 0 });
});

test("a long plan shows 12 steps from the one before the current step", () => {
  const steps = [
    ...Array.from({ length: 6 }, (_, i) => done(`d${i}`)),
    running("r"),
    ...Array.from({ length: 13 }, (_, i) => waiting(`w${i}`)),
  ];
  const view = todoWindow(steps);
  assert.equal(view.start, 5);
  assert.equal(view.visible.length, 12);
  assert.equal(view.visible[1]?.step, "r");
  assert.equal(view.hiddenBefore, 5);
  assert.equal(view.openAfter, 3);
});

test("with no running step the window anchors on the first open step, and never runs past the end", () => {
  const steps = [...Array.from({ length: 15 }, (_, i) => done(`d${i}`)), waiting("w")];
  const view = todoWindow(steps);
  assert.equal(view.start, 4);
  assert.equal(view.visible.at(-1)?.step, "w");
  assert.equal(todoWindow(steps.map((s) => ({ ...s, status: "completed" as const }))).start, 4);
});
