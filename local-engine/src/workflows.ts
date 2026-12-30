/**
 * Workflows: files that list steps for agents, the runs of those files, and the questions they ask.
 * T3 keeps them off until the user turns them on. Then the runs are empty and each request is refused.
 */
import type { Context } from "./context.ts";
import { LocalChatError, type WorkflowInfo, type WorkflowLinkInfo, type WorkflowQuestionInfo, type WorkflowRunInfo, type WorkflowsApi, type WorkflowStepInfo } from "./types.ts";
import {
  applyWorkflowRunsUpdate,
  readWorkflowQuestion,
  type RpcSuccess,
  type T3WorkflowQuestion,
  type T3WorkflowRun,
  type T3WorkflowRunsSnapshot,
  type T3WorkflowStep,
  workflowAgentSummary,
  workflowAnswer,
  workflowReferenceLabel,
  workflowResultLines,
  WS_METHODS,
} from "./t3.ts";

/** T3's own rule. Another name is refused there, with a text in English. */
const FILE_NAME = /^[A-Za-z0-9_][\w.-]*\.(ts|mts|js|mjs)$/;

/** T3's first file, with Skynet's name for the global. The sidecar gives both names. */
const TEMPLATE = `const { workflow, step, agent, ask, stop } = Skynet;

workflow(
  "my-workflow",
  { version: 1, payload: Schema.Struct({}) },
  Effect.fn(function* () {
    // yield* agent("first", { project: "/path/to/project", brief: "What to do." });
  }),
);
`;

/** T3 may add a kind. One with a web address opens as a page. */
const LINK_KINDS: Partial<Record<string, WorkflowLinkInfo["kind"]>> = { pullRequest: "pull-request", issue: "issue" };

function text(value: { readonly toString: () => string } | null | undefined): string | undefined {
  return value == null || value === "" ? undefined : String(value);
}

/** What a workflow or a step gave back, as markdown. */
function markdown(result: T3WorkflowRun["result"]): string | undefined {
  const lines = workflowResultLines(result);
  return text(lines.map(({ label, value }) => (label === null ? value : `**${label}:** ${value}`)).join("\n\n"));
}

function toRun(run: T3WorkflowRun): WorkflowRunInfo {
  return {
    id: run.runId,
    title: run.title,
    workflow: run.workflow,
    status: run.status,
    detail: text(run.detail),
    result: markdown(run.result),
    retired: run.retired,
    step: run.progress?.step?.name,
    stepsDone: run.progress?.done ?? 0,
    startedAt: run.startedAt,
    updatedAt: run.updatedAt,
    endedAt: text(run.endedAt),
  };
}

function toQuestion(question: T3WorkflowQuestion): WorkflowQuestionInfo {
  const { title, body, links, choices } = readWorkflowQuestion(question);
  return {
    runId: question.runId,
    name: question.name,
    title,
    body: text([...(body === null ? [] : [body]), ...links.map(({ label, url }) => `[${label}](<${url}>)`)].join("\n\n")),
    choices: choices.map(({ value, description, requireReason }) => ({ value, description: text(description), needsReason: requireReason })),
    askedAt: question.askedAt,
    chatId: text(question.thread?.threadId),
  };
}

/** T3 keeps only the answer of an answered question, so its title is the name of the step. */
function toAnswered(runId: string, step: T3WorkflowStep): WorkflowQuestionInfo[] {
  const answer = step.kind === "ask" ? workflowAnswer(step.result) : null;
  if (answer === null) return [];
  return [
    {
      runId,
      name: step.name,
      title: step.name,
      choices: [],
      askedAt: step.startedAt,
      answer: { value: answer.choice, reason: text(answer.reason), at: answer.answeredAt ?? step.endedAt ?? step.startedAt },
    },
  ];
}

/** What a step gave back: an agent's closing words first, then its facts. An answer shows as the question. */
function output(step: T3WorkflowStep): string | undefined {
  if (step.kind === "ask") return undefined;
  if (step.kind !== "agent") return markdown(step.result);
  const { said, facts } = workflowAgentSummary(step);
  return text([...(said === null ? [] : [said]), ...facts.map(({ label, value }) => `**${label}:** ${value}`)].join("\n\n"));
}

/** The triggers of each workflow, by its name. */
function toInfo(workflows: T3WorkflowRunsSnapshot["workflows"]): WorkflowInfo[] {
  return workflows.map(({ name, triggers }) => ({ name, triggers: [...triggers] }));
}

export function createWorkflows({ connection, shell }: Context): WorkflowsApi {
  const accountOf = (chatId: string): string | undefined => {
    try {
      return shell.thread(chatId).modelSelection.instanceId;
    } catch {
      return undefined; // The user deleted the chat.
    }
  };

  const toStep = (step: T3WorkflowStep): WorkflowStepInfo => ({
    name: step.name,
    kind: step.kind,
    status: step.status,
    attempts: step.attempts,
    ...(step.kind === "sleep" ? { wakesAt: text(step.detail) } : { detail: text(step.detail) }),
    output: output(step),
    ...(step.threadId === null ? {} : { agent: { chatId: step.threadId, account: accountOf(step.threadId) } }),
    ahead: step.ahead,
    startedAt: step.startedAt,
    endedAt: text(step.endedAt),
  });

  const toResult = ({ changed, problems }: RpcSuccess<typeof WS_METHODS.workflowsSaveDefinition>) => {
    // Every other call is refused while workflows are off. This one gives a text about T3's settings.
    if (!changed && problems.some(({ message }) => message.startsWith("Workflows are off"))) {
      throw new LocalChatError("refused", "Workflows are off.");
    }
    return { saved: changed, problems: problems.map(({ message, line }) => ({ message, line })) };
  };
  /** T3 answers the switch before its workflows start. A call before that is refused as if they were off. */
  const started = async () => {
    for (let left = 100; left > 0; left--) {
      try {
        return void (await connection.call(WS_METHODS.workflowsAbout, { subject: "none" }));
      } catch (error) {
        if (!(error instanceof LocalChatError) || error.code !== "refused" || left === 1) throw error;
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
    }
  };
  const checkName = (name: string) => {
    if (!FILE_NAME.test(name)) throw new LocalChatError("invalid", "This is not a name for a workflow file.");
  };

  return {
    async enabled(on) {
      const settings =
        on == null
          ? await connection.call(WS_METHODS.serverGetSettings, {})
          : await connection.call(WS_METHODS.serverUpdateSettings, { patch: { workflowsEnabled: on } });
      if (on) await started();
      return settings.workflowsEnabled;
    },

    watch: (onChange, onError) => {
      let held: T3WorkflowRunsSnapshot | undefined;
      return connection.subscribe(
        WS_METHODS.workflowsSubscribe,
        () => ({ changes: true }),
        (update) => {
          held = applyWorkflowRunsUpdate(held, update);
          onChange({
            runs: held.runs.map(toRun),
            questions: held.questions.map(toQuestion),
            workflows: toInfo(held.workflows),
            filesRevision: held.definition?.revision ?? 0,
          });
        },
        onError,
      );
    },

    watchCount: (onChange, onError) =>
      connection.subscribe(WS_METHODS.workflowsCounts, () => ({}), ({ needsYou }) => onChange(needsYou), onError),

    async run(runId) {
      await shell.ready();
      const { run, steps, references, questions = [] } = await connection.call(WS_METHODS.workflowsGet, { runId });
      return {
        run: toRun(run),
        steps: steps.map(toStep),
        links: references.flatMap((reference): WorkflowLinkInfo[] =>
          reference.kind === "thread" || reference.url === null
            ? []
            : [{ kind: LINK_KINDS[reference.kind] ?? "page", title: reference.title || workflowReferenceLabel(reference), url: reference.url }],
        ),
        questions: [...steps.flatMap((step) => toAnswered(run.runId, step)), ...questions.map(toQuestion)],
      };
    },

    async runOfChat(chatId) {
      await shell.ready();
      const own = shell.thread(chatId).workflowRun?.runId;
      if (own) return own;
      const { runs } = await connection.call(WS_METHODS.workflowsAbout, { subject: chatId });
      return runs.toSorted((a, b) => b.startedAt.localeCompare(a.startedAt))[0]?.runId ?? null;
    },

    async answer(runId, name, choice, reason) {
      await connection.call(WS_METHODS.workflowsAnswer, { runId, name, choice, ...(reason ? { reason } : {}) });
    },
    async resume(runId) {
      await connection.call(WS_METHODS.workflowsResume, { runId });
    },
    async cancel(runId) {
      await connection.call(WS_METHODS.workflowsCancel, { runId });
    },

    async files() {
      const { directory, files, problems } = await connection.call(WS_METHODS.workflowsGetDefinition, {});
      return {
        directory,
        template: TEMPLATE,
        files: files.map((file) => ({
          name: file.name,
          source: file.source,
          workflows: file.workflows.map((key) => key.replace(/@[^@]*$/, "")),
          // Two files can clash. T3 tells that apart from the files, so each file that it names shows it.
          problems: [...file.problems, ...problems.filter((problem) => problem.file === file.name)].map(({ message, line }) => ({ message, line })),
        })),
      };
    },
    async saveFile(name, source) {
      checkName(name);
      return toResult(await connection.call(WS_METHODS.workflowsSaveDefinition, { name, source }));
    },
    async deleteFile(name) {
      checkName(name);
      return toResult(await connection.call(WS_METHODS.workflowsDeleteDefinition, { name }));
    },
  };
}
