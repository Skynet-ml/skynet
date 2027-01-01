import * as React from "react";

import { engineCall, keepEngineWatch } from "@/features/local-engine";
import type { WorkflowList, WorkflowsApi } from "@/features/local-engine/types";
import { START_WAIT_MS, engineStarts, watchWorkflows } from "../lib/engine";

/** How many questions and paused runs wait for the user. Zero while `on` is false. */
export function useWaitingWorkflows(on: boolean): number {
  const [count, setCount] = React.useState(0);
  React.useEffect(() => {
    if (!on) return;
    const stop = keepEngineWatch<number>("workflows", "watchCount", [], setCount, (error) => {
      if (error.reason === "off" || error.reason === "failed") setCount(0);
    });
    return () => {
      stop();
      setCount(0);
    };
  }, [on]);
  return count;
}

/** The runs, open questions and workflows. `off` means that the user did not turn workflows on. */
export function useWorkflowList() {
  const [on, setOn] = React.useState<boolean | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [list, setList] = React.useState<WorkflowList | null>(null);
  const [turn, setTurn] = React.useState(0);

  React.useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const ask = () =>
      void engineCall<boolean>("workflows", "enabled").then(
        (now) => live && setOn(now),
        (error: unknown) => {
          if (!live) return;
          if (engineStarts(error)) timer = setTimeout(ask, START_WAIT_MS);
          else setFailed(true);
        },
      );
    ask();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [turn]);

  React.useEffect(() => {
    if (!on) return;
    return watchWorkflows(setList, () => setFailed(true));
  }, [on, turn]);

  return {
    load: failed
      ? ("failed" as const)
      : on === false
        ? ("off" as const)
        : list
          ? ("ready" as const)
          : ("loading" as const),
    list,
    /** Rejects when the engine did not turn them on. */
    turnOn: async () => setOn(await engineCall<boolean>("workflows", "enabled", true)),
    /** Rejects when the engine did not turn them off. */
    turnOff: async () => {
      setOn(await engineCall<boolean>("workflows", "enabled", false));
      setList(null);
    },
    reload: () => {
      setFailed(false);
      setOn(null);
      setList(null);
      setTurn((last) => last + 1);
    },
  };
}

export type RunDetail = Awaited<ReturnType<WorkflowsApi["run"]>>;

/** One run in full. It reads again when `stamp` changes, and keeps the last answer until then. */
export function useRunDetail(id: string | null, stamp: string) {
  const [answer, setAnswer] = React.useState<{ id: string; detail: RunDetail | null } | null>(null);
  const turn = React.useRef(0);
  const open = React.useRef(id);
  const read = React.useCallback(async () => {
    // A change of the last run can answer after the user opens another one.
    if (!id || open.current !== id) return;
    const now = ++turn.current;
    const detail = await engineCall<RunDetail>("workflows", "run", id).catch(() => null);
    if (now !== turn.current) return;
    // A later read that fails keeps the steps that show.
    setAnswer((last) => (detail || last?.id !== id || !last.detail ? { id, detail } : last));
  }, [id]);
  React.useEffect(() => {
    open.current = id;
    void read();
    return () => void turn.current++;
  }, [id, read, stamp]);

  const current = answer?.id === id ? answer : null;
  return {
    detail: current?.detail ?? null,
    load: !current ? ("loading" as const) : current.detail ? ("ready" as const) : ("failed" as const),
    read,
    /** Shows the bones again. */
    retry: () => {
      setAnswer(null);
      void read();
    },
  };
}

export type FileList = Awaited<ReturnType<WorkflowsApi["files"]>>;

/** The workflow files. They are read again when the engine sees a change on the disk. */
export function useWorkflowFiles(on: boolean, revision: number | undefined) {
  const [files, setFiles] = React.useState<FileList | null>(null);
  const [failed, setFailed] = React.useState(false);
  const turn = React.useRef(0);
  const read = React.useCallback(async () => {
    const now = ++turn.current;
    const next = await engineCall<FileList>("workflows", "files").catch(() => null);
    if (now !== turn.current) return;
    if (next) setFiles(next);
    setFailed(!next);
  }, []);
  React.useEffect(() => {
    if (on) void read();
  }, [on, revision, read]);
  return {
    files,
    load: files ? ("ready" as const) : failed ? ("failed" as const) : ("loading" as const),
    read,
    retry: () => {
      setFailed(false);
      void read();
    },
  };
}

/** The run that a chat belongs to. `ask` changes when the answer can be another one. */
export function useRunOfChat(chatId: string | null, ask: unknown) {
  const [answer, setAnswer] = React.useState<{
    chatId: string;
    run: string | null;
    failed: boolean;
  } | null>(null);
  const [turn, setTurn] = React.useState(0);
  React.useEffect(() => {
    if (!chatId) return;
    let live = true;
    void engineCall<string | null>("workflows", "runOfChat", chatId).then(
      (run) => live && setAnswer({ chatId, run, failed: false }),
      () =>
        live &&
        setAnswer((last) => (last?.chatId === chatId && last.run ? last : { chatId, run: null, failed: true })),
    );
    return () => {
      live = false;
    };
  }, [chatId, ask, turn]);
  const current = answer?.chatId === chatId ? answer : null;
  return {
    run: current?.run ?? null,
    load: !current ? ("loading" as const) : current.failed ? ("failed" as const) : ("ready" as const),
    retry: () => {
      setAnswer(null);
      setTurn((last) => last + 1);
    },
  };
}

/** Tells if a chat belongs to a run, or if its own CLI ran a workflow. It asks again when `ask` changes. */
export function useHasWorkflow(chatId: string | null, ask: unknown): boolean {
  const { run } = useRunOfChat(chatId, ask);
  const [own, setOwn] = React.useState<string | null>(null);
  React.useEffect(() => {
    if (!chatId) return;
    let live = true;
    void engineCall<unknown[]>("workflows", "ofChat", chatId).then(
      (workflows) => live && workflows?.length && setOwn(chatId),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [chatId, ask]);
  return run !== null || (chatId !== null && own === chatId);
}
