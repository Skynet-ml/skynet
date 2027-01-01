/** One stream of the engine's workflow list for all callers, and the engine's answers in the page's types. */
import { EngineError, engineWatch } from "@/features/local-engine";
import type {
  WorkflowList,
  WorkflowQuestionInfo,
  WorkflowRunInfo,
  WorkflowStepInfo,
} from "@/features/local-engine/types";
import type { UsageCli } from "@/shared/lib/cli-providers";
import type { WorkflowQuestion, WorkflowRun, WorkflowStep } from "../types";

/** The engine tells no time for its start, so a read asks again after this. */
export const START_WAIT_MS = 2_000;

export const engineStarts = (error: unknown) =>
  error instanceof EngineError && error.reason === "starting";

interface Listener {
  onList: (list: WorkflowList) => void;
  /** The stream ended for good. The next caller starts a new one. */
  onEnd: () => void;
}

const listeners = new Set<Listener>();
let latest: WorkflowList | null = null;
let stop: (() => void) | null = null;

/** Calls back with the full list now and after each change. Call the result to stop. */
export function watchWorkflows(onList: Listener["onList"], onEnd: () => void): () => void {
  const listener: Listener = { onList, onEnd };
  listeners.add(listener);
  if (latest) onList(latest);
  stop ??= engineWatch<WorkflowList>(
    "workflows",
    "watch",
    [],
    (list) => {
      latest = list;
      for (const each of [...listeners]) each.onList(list);
    },
    (error) => {
      if (error.code === "disconnected" && error.reason !== "off" && error.reason !== "failed") return;
      stop = null;
      latest = null;
      for (const each of [...listeners]) each.onEnd();
    },
  );
  return () => {
    listeners.delete(listener);
    if (listeners.size > 0) return;
    stop?.();
    stop = null;
    latest = null;
  };
}

/** The command-line app of an engine account, for example `claudeAgent-work`. */
function cliOf(account: string | null | undefined): UsageCli | undefined {
  const kind = account?.match(/^(claudeAgent|codex|antigravity|droid)(-|$)/)?.[1];
  return kind === "claudeAgent" ? "claude" : (kind as UsageCli | undefined);
}

export const toRun = (run: WorkflowRunInfo, waits: boolean): WorkflowRun => ({
  ...run,
  // A run can wait for a time or an event too. An open question is what makes it wait for the user.
  status: waits && run.status === "running" ? "waiting" : run.status,
  detail: run.detail ?? undefined,
  result: run.result ?? undefined,
  step: run.step ?? undefined,
  endedAt: run.endedAt ?? undefined,
  parentId: run.parentId ?? undefined,
  parentStep: run.parentStep ?? undefined,
});

export const toStep = ({ agent, ...step }: WorkflowStepInfo): WorkflowStep => ({
  ...step,
  detail: step.detail ?? undefined,
  output: step.output ?? undefined,
  ahead: step.ahead ?? undefined,
  wakesAt: step.wakesAt ?? undefined,
  endedAt: step.endedAt ?? undefined,
  agent: agent ? { cli: cliOf(agent.account), chatId: agent.chatId } : undefined,
});

export const toQuestion = ({ answer, ...question }: WorkflowQuestionInfo): WorkflowQuestion => ({
  ...question,
  body: question.body ?? undefined,
  chatId: question.chatId ?? undefined,
  choices: question.choices.map((choice) => ({
    ...choice,
    description: choice.description ?? undefined,
  })),
  answer: answer ? { ...answer, reason: answer.reason ?? undefined } : undefined,
});
