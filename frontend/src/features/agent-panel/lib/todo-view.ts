import type { TodoStep } from "@/shared/ui/agent/types";

// The view rules of Claude's to-do list (TodoWrite), kept apart from the panel
// so a node test can check them: the step a row shows, each row's spoken
// status and the visible window of a long plan.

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
