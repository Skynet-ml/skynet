"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { useToolNames } from "@/features/agent-panel";
import {
  ChatWorkflow,
  Workflows,
  type FileActions,
  type OpenItem,
  type RunActions,
} from "@/features/workflows";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { AgentThread, ChatTranscript, Composer } from "@/shared/ui/agent";
import { PreviewFrame, type PreviewState } from "../preview-frame";
import {
  sampleDetail,
  sampleFiles,
  sampleQuestions,
  sampleRuns,
  TEMPLATE,
  type Words,
} from "./sample";
import samples from "./workflows-sample.json";

const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export function WorkflowsPreview({ texts, now }: { texts: ScreenTexts; now: number }) {
  return (
    <PreviewFrame
      texts={texts}
      states={["ready", "loading", "failed", "empty", "long"]}
      cases={samples.cases}
    >
      {({ state, current, he }) => (
        <Sample
          first={state}
          beside={current === "chat"}
          words={samples[he ? "he" : "en"]}
          now={now}
        />
      )}
    </PreviewFrame>
  );
}

function Sample({
  first,
  beside,
  words,
  now,
}: {
  first: PreviewState;
  beside: boolean;
  words: Words;
  now: number;
}) {
  const [state, setState] = React.useState(first);
  const [runs, setRuns] = React.useState(() => {
    if (first === "empty") return [];
    const all = sampleRuns(words, now);
    if (first !== "long") return all;
    const more = Array.from({ length: 40 }, (_, n) => ({
      ...all[n % 8]!,
      id: `long-${n}`,
      title: `${words.long} ${n + 1}`,
      workflow: `check-every-page-of-the-shop-and-its-help-center-${n % 3}`,
    }));
    return [...all, ...more];
  });
  const [questions, setQuestions] = React.useState(() => sampleQuestions(words, now));
  const [files, setFiles] = React.useState(() => (first === "empty" ? [] : sampleFiles(words)));
  const [open, setOpen] = React.useState<OpenItem | null>(null);

  const load = state === "loading" || state === "failed" ? state : "ready";
  const change = (id: string, next: Partial<(typeof runs)[number]>) =>
    setRuns((all) => all.map((run) => (run.id === id ? { ...run, ...next } : run)));

  const actions: RunActions & FileActions = {
    answer: async (runId, name, value, reason) => {
      await pause(900);
      const at = new Date().toISOString();
      setQuestions((all) =>
        all.map((question) =>
          question.runId === runId && question.name === name
            ? { ...question, answer: { value, reason, at } }
            : question,
        ),
      );
      change(runId, { status: "completed", result: words.result, endedAt: at, updatedAt: at });
      return true;
    },
    resume: (id) => change(id, { status: "running", detail: undefined }),
    cancel: (id) => {
      const at = new Date().toISOString();
      change(id, { status: "cancelled", detail: undefined, endedAt: at, updatedAt: at });
    },
    openChat: () => toast.info(words.opened),
    reloadRun: () => setState("ready"),
    saveFile: async (name, source) => {
      await pause(700);
      const line = source.split("\n").findIndex((text) => text.includes("agnt(")) + 1;
      const file = {
        name,
        source,
        workflows: [...source.matchAll(/workflow\("([^"]+)"/g)].map((match) => ({
          name: match[1] ?? "",
          triggers: [],
        })),
        problems: line ? [{ message: words.problem, line }] : [],
      };
      setFiles((all) =>
        all.some((old) => old.name === name)
          ? all.map((old) => (old.name === name ? file : old))
          : [...all, file],
      );
      return true;
    },
    deleteFile: (name) => setFiles((all) => all.filter((file) => file.name !== name)),
  };

  const detailOf = (id: string) => {
    const run = runs.find((one) => one.id === id);
    if (!run) return null;
    const detail = sampleDetail(run, words);
    // After "continue", the failed step runs again.
    if (run.status !== "running") return detail;
    return {
      ...detail,
      steps: detail.steps.map((step) =>
        step.status === "failed"
          ? {
              ...step,
              status: "running" as const,
              attempts: step.attempts + 1,
              detail: undefined,
              startedAt: new Date().toISOString(),
              endedAt: undefined,
            }
          : step,
      ),
    };
  };

  const [run] = runs;
  if (beside) {
    return (
      <div className="flex h-full min-h-0">
        <Chat words={words} />
        <aside className="flex w-full min-w-0 flex-col border-s border-border/40 md:w-[30rem]">
          {run && (
            <ChatWorkflow
              run={run}
              questions={questions}
              detail={detailOf(run.id)}
              load={load}
              actions={actions}
            />
          )}
        </aside>
      </div>
    );
  }
  return (
    <Workflows
      runs={runs}
      questions={questions}
      files={files}
      directory="~/.skynet/workflows"
      template={TEMPLATE}
      load={load}
      onReload={() => setState("ready")}
      open={open}
      onOpen={setOpen}
      detail={open?.kind === "run" ? detailOf(open.id) : null}
      detailLoad="ready"
      actions={actions}
    />
  );
}

function Chat({ words }: { words: Words }) {
  const toolNames = useToolNames(undefined);
  const [message, setMessage] = React.useState("");
  return (
    <section className="hidden min-w-0 flex-1 flex-col md:flex">
      <AgentThread streaming={false} isEmpty={false} emptyState={null} scrollDeps={[]}>
        <ChatTranscript
          toolNames={toolNames}
          messages={[
            { role: "user", content: words.chat_user },
            { role: "assistant", content: words.chat_agent },
          ]}
          streaming={false}
          editAndResend={() => false}
          editable={false}
        />
      </AgentThread>
      <Composer
        value={message}
        onChange={setMessage}
        onSubmit={() => setMessage("")}
        placeholder=""
        streaming={false}
        attachments={false}
        dictation={false}
      />
    </section>
  );
}
