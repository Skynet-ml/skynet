import type { WorkflowStep } from "../types";

const start = (step: WorkflowStep) => Date.parse(step.startedAt);
const end = (step: WorkflowStep) => (step.endedAt ? Date.parse(step.endedAt) : Infinity);

/**
 * Put steps that ran at the same time in one group, in the order they started.
 * A step joins a group only when it overlaps with every step in it.
 */
export function groupSteps(steps: WorkflowStep[]): WorkflowStep[][] {
  const groups: WorkflowStep[][] = [];
  for (const step of [...steps].sort((a, b) => start(a) - start(b))) {
    const last = groups.at(-1);
    if (last && start(step) < Math.min(...last.map(end))) last.push(step);
    else groups.push([step]);
  }
  return groups;
}

/** The name of a new workflow file, with `.ts` when the user gave no ending. */
export function fileName(input: string): string {
  const name = input.trim();
  return !name || /\.m?[jt]s$/.test(name) ? name : `${name}.ts`;
}

/** The engine takes only these names, in its own folder. */
export const isFileName = (name: string) => /^[A-Za-z0-9_][\w.-]*$/.test(name);

/** Seconds between two times; until now when the second is absent. */
export function secondsBetween(from: string, to?: string): number {
  return Math.max(0, ((to ? Date.parse(to) : Date.now()) - Date.parse(from)) / 1000);
}
