import type {
  WorkflowFile,
  WorkflowQuestion,
  WorkflowRun,
  WorkflowRunDetail,
  WorkflowStep,
} from "@/features/workflows";
import type samples from "./workflows-sample.json";

export type Words = typeof samples.en;

export const TEMPLATE = `const { workflow, step, agent, ask, stop } = Skynet;

workflow("my-workflow", { version: 1 }, function* () {
  const review = yield* agent("Review the code", {
    prompt: "Review the last commit.",
  });
  yield* ask("Approve", { title: "Continue?", choices: ["Yes", "No"] });
});
`;

const RELEASE = `const { workflow, step, agent, ask, parallel } = Skynet;

workflow("release", { version: 3 }, function* ({ version }) {
  yield* step("Read the changes", readChanges);

  yield* parallel([
    agent("Review the code", { prompt: \`Review release \${version}.\` }),
    agent("Review the security", { prompt: "Look for security problems." }),
  ]);

  yield* agent("Write the release notes", { prompt: "Write short notes." });

  const answer = yield* ask("Approve the release", {
    title: \`Publish version \${version} now?\`,
    choices: ["Publish", "Change the notes", "Do not publish"],
  });
  if (answer.choice === "Publish") yield* step("Publish", publish);
});
`;

export function sampleRuns(words: Words, now: number): WorkflowRun[] {
  const ago = (minutes: number) => new Date(now - minutes * 60_000).toISOString();
  const run = (
    n: number,
    workflow: string,
    status: WorkflowRun["status"],
    from: number,
    updated: number,
    more: Partial<WorkflowRun> = {},
  ): WorkflowRun => ({
    id: String(n),
    title: words.titles[n] ?? "",
    workflow,
    status,
    stepsDone: 4,
    startedAt: ago(from),
    updatedAt: ago(updated),
    ...(status === "running" || status === "waiting" || status === "paused"
      ? {}
      : { endedAt: ago(updated) }),
    ...more,
  });
  return [
    run(0, "release", "waiting", 42, 9, { step: words.step.approve }),
    run(1, "update-library", "paused", 75, 31, {
      step: words.step.tests,
      detail: words.paused,
      stepsDone: 2,
    }),
    run(2, "fix-issue", "running", 12, 1, { step: words.step.fix, stepsDone: 1 }),
    run(3, "nightly-check", "waiting", 50, 14, { step: words.step.pause, stepsDone: 2 }),
    run(4, "sort-issues", "waiting", 6, 3, { step: words.step.turn, stepsDone: 1 }),
    run(5, "release", "completed", 2900, 2840, { result: words.result, stepsDone: 7 }),
    run(6, "translate-pages", "cancelled", 1600, 1570, { stepsDone: 2 }),
    run(7, "nightly-check", "skipped", 1500, 1499, { detail: words.ended, stepsDone: 1 }),
    run(8, "move-images", "paused", 4400, 4300, {
      step: words.step.tests,
      detail: words.paused,
      retired: true,
      stepsDone: 2,
    }),
  ];
}

export function sampleQuestions(words: Words, now: number): WorkflowQuestion[] {
  const [publish, change, no] = words.ask.choices.map(([value = "", description]) => ({
    value,
    description,
  }));
  if (!publish || !change || !no) return [];
  const question = (runId: string, minutes: number): WorkflowQuestion => ({
    runId,
    name: words.step.approve,
    title: words.ask.title,
    body: words.ask.body,
    choices: [publish, { ...change, needsReason: true }, no],
    askedAt: new Date(now - minutes * 60_000).toISOString(),
    chatId: "notes",
  });
  return [
    question("0", 9),
    {
      ...question("5", 2850),
      answer: {
        value: publish.value,
        reason: words.ask.old,
        at: new Date(now - 2845 * 60_000).toISOString(),
      },
    },
  ];
}

/** The steps of a run, made from its status. */
export function sampleDetail(run: WorkflowRun, words: Words): WorkflowRunDetail {
  const at = (minutes: number) =>
    new Date(Date.parse(run.startedAt) + minutes * 60_000).toISOString();
  const step = (
    key: keyof Words["step"],
    kind: WorkflowStep["kind"],
    from: number,
    to: number | null,
    more: Partial<WorkflowStep> = {},
  ): WorkflowStep => ({
    name: words.step[key],
    kind,
    status: to === null ? "running" : "completed",
    attempts: 1,
    startedAt: at(from),
    endedAt: to === null ? undefined : at(to),
    ...more,
  });
  const claude = (chatId: string) => ({ agent: { cli: "claude" as const, chatId } });
  const codex = (chatId: string) => ({ agent: { cli: "codex" as const, chatId } });
  const read = step("read", "step", 0, 1, { output: words.out.read });
  const pull = {
    kind: "pull-request" as const,
    title: `${run.title} #212`,
    url: "https://example.com/pull/212",
  };

  switch (run.workflow) {
    case "release": {
      const done = run.status === "completed" ? 55 : null;
      const steps = [
        read,
        step("code", "agent", 1, 14, { ...claude("code"), output: words.out.code }),
        step("security", "agent", 1.1, 9, { ...codex("security"), output: words.out.security }),
        step("notes", "agent", 14, 33, { ...claude("notes"), output: words.out.notes }),
        step("approve", "ask", 33, done),
      ];
      if (done) steps.push(step("publish", "step", 55, 60));
      return { steps, links: [pull] };
    }
    case "update-library":
    case "move-images":
      return {
        steps: [
          read,
          step("upgrade", "agent", 1, 20, codex("upgrade")),
          step("tests", "step", 20, 44, {
            status: "failed",
            attempts: 3,
            detail: words.paused,
          }),
        ],
        links: [],
      };
    case "fix-issue":
      return {
        steps: [read, step("fix", "agent", 1, null, claude("fix"))],
        links: [{ kind: "issue", title: `${run.title} #88`, url: "https://example.com/issues/88" }],
      };
    case "sort-issues":
      return { steps: [read, step("turn", "queue", 1, null, { ahead: 2 })], links: [] };
    case "nightly-check":
      return {
        steps:
          run.status === "skipped"
            ? [read]
            : [
                read,
                step("ci", "wait", 1, 20, { detail: words.ci }),
                step("pause", "sleep", 36, null, {
                  wakesAt: new Date(Date.now() + 14 * 60_000).toISOString(),
                }),
              ],
        links: [],
      };
    default:
      return {
        steps: [
          read,
          step("fix", "agent", 1, 12, { ...codex("fix"), output: words.out.fix }),
          step("ci", "wait", 12, null, { detail: words.ci }),
        ],
        links: [],
      };
  }
}

export function sampleFiles(words: Words): WorkflowFile[] {
  return [
    {
      name: "release.ts",
      source: RELEASE,
      workflows: [{ name: "release", triggers: [] }],
      problems: [],
    },
    {
      name: "issues.ts",
      source: TEMPLATE.replace("my-workflow", "fix-issue"),
      workflows: [
        { name: "fix-issue", triggers: [] },
        { name: "sort-issues", triggers: [words.every] },
      ],
      problems: [],
    },
    {
      name: "nightly.ts",
      source: TEMPLATE.replace("my-workflow", "nightly-check").replace("* agent(", "* agnt("),
      workflows: [{ name: "nightly-check", triggers: [words.night] }],
      problems: [{ message: words.problem, line: 4 }],
    },
    { name: "helpers.ts", source: "export const LIMIT = 5;\n", workflows: [], problems: [] },
  ];
}
