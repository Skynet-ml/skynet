import type { TodoStep } from "@/shared/ui/agent/types";

// The view rules of Claude's to-do list (TodoWrite), kept apart from the card
// so a node test can check them: the step a row shows, the folded leading
// steps, the rail fill and each row's spoken status.

/** Completed steps at the top that stay visible above the fold. */
const VISIBLE_DONE = 2;

/** The text a row shows: the running step's `activeForm`, else its imperative text. */
export function todoTitle(step: TodoStep): string {
  return (step.status === "in_progress" && step.activeForm) || step.step;
}

/** The index of the step in progress, or -1 when no step runs. */
export function todoCurrentIndex(steps: readonly TodoStep[]): number {
  return steps.findIndex((s) => s.status === "in_progress");
}

/** Whether every step is completed. An empty list is not done. */
export function todoAllDone(steps: readonly TodoStep[]): boolean {
  return steps.length > 0 && steps.every((s) => s.status === "completed");
}

/**
 * The counter's step number: the running step's place, else the count of
 * completed steps.
 */
export function todoCounterStep(steps: readonly TodoStep[]): number {
  const current = todoCurrentIndex(steps);
  return current >= 0 ? current + 1 : steps.filter((s) => s.status === "completed").length;
}

/** How many leading completed steps fold behind "N earlier steps"; the last two stay visible. */
export function todoFoldCount(steps: readonly TodoStep[]): number {
  const firstOpen = steps.findIndex((s) => s.status !== "completed");
  const leading = firstOpen < 0 ? steps.length : firstOpen;
  return Math.max(0, leading - VISIBLE_DONE);
}

/** How much of a row's rail segment is filled: all of it, down to the knob, or none. */
export type RailFill = "whole" | "toKnob" | "none";

/** The rail fill of each row: completed rows fill whole, the running row fills to its knob. */
export function todoRailFill(steps: readonly TodoStep[]): RailFill[] {
  return steps.map((s) =>
    s.status === "completed" ? "whole" : s.status === "in_progress" ? "toKnob" : "none",
  );
}

/** A row's spoken status. A step left in progress after the turn ends reads as stopped. */
export type TodoRowState = "completed" | "in_progress" | "stopped" | "pending";

/** The spoken status of one row. */
export function todoRowState(step: TodoStep, live: boolean): TodoRowState {
  if (step.status === "in_progress") return live ? "in_progress" : "stopped";
  return step.status;
}

/** The steps a long plan shows, and how many it leaves out above and below. */
export interface TodoWindow {
  start: number;
  visible: readonly TodoStep[];
  hiddenBefore: number;
  /** The steps left out below that are not completed yet. */
  openAfter: number;
}

/**
 * The plan's visible window: at most `size` steps, from the step before the
 * current one (the running step, else the first open one), so the user sees
 * the step just finished and what comes next.
 */
export function todoWindow(steps: readonly TodoStep[], size = 12): TodoWindow {
  const running = todoCurrentIndex(steps);
  const current = running >= 0 ? running : steps.findIndex((s) => s.status !== "completed");
  const anchor = current >= 0 ? current : steps.length;
  const start = Math.max(0, Math.min(anchor - 1, steps.length - size));
  const after = steps.slice(start + size);
  return {
    start,
    visible: steps.slice(start, start + size),
    hiddenBefore: start,
    openAfter: after.filter((s) => s.status !== "completed").length,
  };
}
