import type { AgentMessage, TodoList, TodoStep } from "@/shared/ui/agent/types";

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

/** The chat's latest to-do list: each update replaces the last, live or saved. An empty list clears it. */
function latestTodosAt(messages: readonly AgentMessage[]): { todos: TodoList; at: number } | null {
  const at = messages.findLastIndex((m) => m.todos);
  const todos = messages[at]?.todos;
  return todos?.steps.length ? { todos, at } : null;
}

/**
 * Whether a message starts a turn, a hidden one too. A message sent during a turn belongs to that
 * turn: live it stands between two parts of the reply, but the server saves it above the whole reply.
 */
const startsTurn = (m: AgentMessage) => m.role === "user" && !m.steer;

/** Whether a message starts a turn of the user. The app writes the hidden ones, so their work goes on in the same turn. */
const asks = (m: AgentMessage) => startsTurn(m) && !m.hidden;

/**
 * The turn of the latest to-do list: the user's message that started it, up to
 * the one that starts the next turn. Empty when the chat shows no list.
 */
export function listTurn(messages: readonly AgentMessage[]): readonly AgentMessage[] {
  const found = latestTodosAt(messages);
  if (!found) return [];
  const next = messages.findIndex((m, i) => i > found.at && asks(m));
  const start = messages.slice(0, found.at).findLastIndex(asks);
  return messages.slice(Math.max(0, start), next < 0 ? undefined : next);
}

/** Mark the running turn's list as cut short, as the server saves it when a turn stops or fails. */
export function cutTodos(messages: AgentMessage[]): AgentMessage[] {
  const at = messages.findLastIndex((m) => m.todos || startsTurn(m));
  const todos = messages[at]?.todos;
  return todos
    ? messages.with(at, { ...messages[at]!, todos: { ...todos, cutShort: true } })
    : messages;
}

/**
 * The steps after their turn ended normally: Claude leaves a lone last step running, and it is done.
 * Keep in sync with `_ended_todos` in the backend's generalist_agent.py.
 */
function endedSteps(steps: TodoStep[]): TodoStep[] {
  const last = steps.at(-1);
  return last?.status === "in_progress" && steps.slice(0, -1).every((s) => s.status === "completed")
    ? [...steps.slice(0, -1), { ...last, status: "completed" }]
    : steps;
}

/** What the plan shows now, or null when it is hidden. */
export interface PlanState {
  todos: TodoList;
  /** The list is from a turn before the user's latest message. */
  stale: boolean;
  /** The agent works on the list now: the running step spins. */
  working: boolean;
}

/**
 * When Claude's plan under the latest message shows. While the agent works,
 * it shows the latest list; a list from before the user's latest message
 * shows with a note, unless every step is done. When the turn ends the plan
 * goes, unless the turn was cut short with steps still open, or `tasks` of it
 * still run in the background.
 */
export function planState(
  messages: readonly AgentMessage[],
  streaming: boolean,
  tasks = 0,
): PlanState | null {
  const found = latestTodosAt(messages);
  if (!found) return null;
  const later = messages.slice(found.at + 1);
  const stale = later.some(asks);
  const ended = !streaming || later.some(startsTurn);
  const { cutShort } = found.todos;
  const steps = ended && !cutShort ? endedSteps(found.todos.steps) : found.todos.steps;
  const allDone = todoAllDone(steps);
  const shows = streaming ? !(stale && allDone) : !stale && (tasks > 0 || (cutShort && !allDone));
  return shows ? { todos: { ...found.todos, steps }, stale, working: streaming } : null;
}
