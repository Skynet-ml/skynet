"use client";

import * as React from "react";

import { onlyChoice, RepositoryPicker } from "@/features/nested-commit";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { DotsThree, GitBranch } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone, TextBone } from "@/shared/ui/skeleton";
import { BusyLabel, Spinner } from "@/shared/ui/spinner";

import { engineCall, engineWatch, openEngineSession } from "../lib/client";
import type { GitPhase, GitRunEvent, RepositoryGitStatus } from "../lib/files-types";
import { gitSteps, hasWork, makesCommit, type GitStep } from "../lib/git-actions";
import { engineMsg } from "../lib/text";
import { useWorktreeProgress } from "../lib/workspace";
import { EngineCommitDialog, type GitRunInput } from "./EngineCommitDialog";
import { EngineLinkedPulls, failureText } from "./EngineLinkedPulls";
import { EnginePublishDialog } from "./EnginePublishDialog";

/** Lines of a Git hook that stay on the screen. */
const HOOK_LINES = 8;

interface Run {
  repository: string;
  step: GitStep;
  phase: GitPhase | null;
  output: string;
  failure: string | null;
  done: Extract<GitRunEvent, { type: "done" }> | null;
}

/** The step that a button outside the card starts. Each click gives a new object. */
export interface QuickGitStep {
  path: string;
  step: GitStep;
}

/**
 * Commit, push, pull and pull request of an engine chat's folder, and the pull requests that the chat follows.
 * A folder with repositories below it first gets the choice of the repository.
 *
 * The caller keys it with the chat, so another chat starts empty.
 */
export function EngineGitCard({
  chatId,
  quick,
  onRun,
  onOpenPull,
}: {
  chatId: string;
  /** Runs at once, with a written commit message and all files. Only a push to the default branch asks first. */
  quick?: QuickGitStep | null;
  onRun?: (state: "working" | "failed" | "done" | null) => void;
  /** Shows a linked pull request beside the chat; false when there is no pane. */
  onOpenPull?: (url: string) => boolean;
}) {
  const [repositories, setRepositories] = React.useState<readonly RepositoryGitStatus[] | null>(null);
  const [problem, setProblem] = React.useState<"off" | "failed" | null>(null);
  const [attempt, retry] = React.useReducer((count: number) => count + 1, 0);
  const [picked, setPicked] = React.useState<string | null>(null);
  const [run, setRun] = React.useState<Run | null>(null);
  const [asks, setAsks] = React.useState<GitRunInput["action"] | null>(null);
  const [publishing, setPublishing] = React.useState<RepositoryGitStatus | null>(null);
  const [adding, setAdding] = React.useState(false);
  const mayRun = usePairedMay("POST /local/engine/v1/git/run");
  const mayLink = usePairedMay("POST /local/engine/v1/pullRequests/link");
  const setup = useWorktreeProgress(chatId);
  // The folder is there only after its setup, so the state is read again then.
  const ready = !setup || setup.phase === "done";
  const leave = React.useRef<() => void>(() => undefined);

  React.useEffect(() => {
    setProblem(null);
    return engineWatch<readonly RepositoryGitStatus[]>(
      "git",
      "watchRepositories",
      [chatId],
      setRepositories,
      (error) => {
        const off = error.reason === "off" || error.reason === "failed";
        if (error.code === "disconnected" && !off) return;
        // Old numbers must not offer an action after the folder or the engine is gone.
        setRepositories(null);
        setProblem(off ? "off" : "failed");
      },
    );
  }, [chatId, attempt, ready]);
  // The action goes on without this card: a stop in the middle can leave a commit without its push.
  React.useEffect(() => () => leave.current(), []);

  const many = (repositories?.length ?? 0) > 1;
  const choices = (repositories ?? []).map((each) => ({
    path: each.path,
    name: each.name,
    submodule: each.submodule,
    changed: each.status.files.length,
    ahead: each.status.remote?.ahead ?? 0,
    open: hasWork(each.status),
  }));
  const wanted = many ? (picked ?? onlyChoice(choices)) : "";
  const chosen = repositories?.find(({ path }) => path === wanted) ?? null;
  const status = chosen?.status ?? null;
  const pick = (path: string) => {
    setAsks(null);
    setPicked(path);
  };

  const change = (part: Partial<Run>) => setRun((now) => now && { ...now, ...part });
  const begin = (step: GitStep) => {
    // Hold the choice: after the action another repository can become the only one with work.
    if (chosen) setPicked(chosen.path);
    setRun({ repository: chosen?.path ?? "", step, phase: null, output: "", failure: null, done: null });
  };

  const start = (input: GitRunInput) => {
    setAsks(null);
    begin(input.action);
    let over = false;
    const session = openEngineSession<GitRunEvent>(
      "git",
      "run",
      [{ chatId, ...(chosen?.path ? { repository: chosen.path } : {}), ...input }],
      (event) => {
        if (event.type === "end") {
          if (!over) change({ failure: failureText(event.error) });
          return;
        }
        const { value } = event;
        if (value.type === "phase") change({ phase: value.phase });
        else if (value.type === "output")
          setRun(
            (now) =>
              now && {
                ...now,
                output: `${now.output}${value.text}`.split("\n").slice(-HOOK_LINES).join("\n"),
              },
          );
        else {
          over = true;
          change(value.type === "done" ? { done: value } : { failure: value.message });
        }
      },
    );
    leave.current = () => session.detach();
  };
  const simple = async (step: "pull" | "init") => {
    begin(step);
    try {
      await engineCall("git", step, chatId, ...(step === "pull" && chosen?.path ? [chosen.path] : []));
      setRun(null);
    } catch (error) {
      change({ failure: failureText(error) });
    }
  };
  const choose = (step: GitStep, now = false) => {
    if (step === "pull" || step === "init") void simple(step);
    else if (step === "publish") {
      if (chosen) setPicked(chosen.path);
      setPublishing(chosen);
    } else if (now ? status?.isDefaultBranch && step !== "commit" : makesCommit(step) || status?.isDefaultBranch) {
      if (chosen) setPicked(chosen.path);
      setAsks(step);
    } else start({ action: step, ...(status?.branch ? { expectedBranch: status.branch } : {}) });
  };

  const working = run !== null && run.failure === null && run.done === null;
  // The result of an action stays with its repository when the user looks at another one.
  const shown = run && run.repository === chosen?.path ? run : null;
  const steps = status ? gitSteps(status) : [];
  const [first, ...others] = steps;
  const state = !run ? null : run.failure !== null ? "failed" : run.done ? "done" : "working";
  React.useEffect(() => onRun?.(state), [onRun, state]);
  const taken = React.useRef<QuickGitStep | null>(null);
  React.useEffect(() => {
    if (!quick || taken.current === quick || !repositories || working) return;
    if (many && chosen?.path !== quick.path) return pick(quick.path);
    taken.current = quick;
    // The folder can change between the click and this read; then the card shows the new step.
    if (first === quick.step) choose(first, true);
  });
  const pull = shown?.done?.pullRequest ?? status?.remote?.pullRequest ?? null;
  const { ahead = 0, behind = 0 } = status?.remote ?? {};
  // The files were gone before the commit, for example because the agent undid them.
  const madeNothing =
    shown?.done && makesCommit(shown.step) && !shown.done.commit && !shown.done.pushed && !shown.done.pullRequest;
  return (
    <>
      {setup && setup.phase !== "done" && (
        <p
          role={setup.phase === "running" ? "status" : "alert"}
          className="flex items-center gap-2 px-4 py-1 text-sm text-muted-foreground"
        >
          {setup.phase === "running" && <Spinner now />}
          {engineMsg(
            setup.phase === "running"
              ? "local_engine.worktree.making"
              : setup.phase === "cancelled"
                ? "local_engine.worktree.cancelled"
                : "local_engine.worktree.failed",
          )}
          {setup.error && <bdi className="min-w-0 break-words text-destructive">{setup.error}</bdi>}
        </p>
      )}
      {ready && !repositories && problem === null && (
        <SkeletonStatus className="px-4 py-1">
          <div className="flex items-center gap-2 rounded-lg border border-border bg-card px-3 py-2 text-sm">
            <span className="min-w-0 flex-1">
              <TextBone>{msg("nested_commit.choose")}</TextBone>
            </span>
            <Bone className="h-6 w-24" />
          </div>
        </SkeletonStatus>
      )}
      {ready && problem === "failed" && (
        <div className="px-4 py-1">
          <InlineErrorRow
            message={msg("nested_commit.failed_load")}
            action={<RetryIconButton label={msg("nested_commit.retry")} onClick={retry} />}
          />
        </div>
      )}
      {repositories && (
        <div className="px-4 py-1">
          <div className="rounded-lg border border-border bg-card px-3 py-2 text-sm">
            <div className="flex items-center gap-2">
              {many ? (
                <RepositoryPicker
                  repositories={choices}
                  chosen={chosen?.path ?? null}
                  disabled={working}
                  onPick={pick}
                />
              ) : (
                <GitBranch className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              )}
              <div className="min-w-0 flex-1 truncate">
                {!status ? null : status.branch ? (
                  <bdi dir="ltr">{status.branch}</bdi>
                ) : (
                  engineMsg(
                    status.isRepository
                      ? "local_engine.git.no_branch"
                      : "local_engine.git.no_repository",
                  )
                )}
                {status?.isRepository && (
                  <span className="text-xs text-muted-foreground">
                    {" "}
                    {[
                      status.files.length > 0 &&
                        engineMsg("local_engine.git.changed", { count: status.files.length }),
                      ahead > 0 && engineMsg("local_engine.git.ahead", { count: ahead }),
                      behind > 0 && engineMsg("local_engine.git.behind", { count: behind }),
                    ]
                      .filter(Boolean)
                      .join(" · ") ||
                      (steps.length === 0 && msg("nested_commit.nothing"))}
                  </span>
                )}
              </div>
              {pull && (
                <a
                  href={pull.url}
                  target="_blank"
                  rel="noreferrer"
                  className="shrink-0 underline-offset-2 hover:underline"
                >
                  {engineMsg("local_engine.git.open_pull", { number: pull.number ?? "" })}
                </a>
              )}
              {first && (
                <Button size="xs" disabled={working || !mayRun} onClick={() => choose(first)}>
                  <BusyLabel busy={working} name={`engine-git-${run?.step ?? first}`}>
                    {engineMsg(`local_engine.git.${first}`)}
                  </BusyLabel>
                </Button>
              )}
              {status?.isRepository && (others.length > 0 || chosen?.path === "") && (
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button
                      variant="ghost"
                      size="icon-xs"
                      disabled={working}
                      aria-label={engineMsg("local_engine.git.more")}
                    >
                      <DotsThree aria-hidden="true" />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {others.map((step) => (
                      <DropdownMenuItem key={step} disabled={!mayRun} onSelect={() => choose(step)}>
                        {engineMsg(`local_engine.git.${step}`)}
                      </DropdownMenuItem>
                    ))}
                    {chosen?.path === "" && (
                      <DropdownMenuItem disabled={!mayLink} onSelect={() => setAdding(true)}>
                        {engineMsg("local_engine.pulls.link")}
                      </DropdownMenuItem>
                    )}
                  </DropdownMenuContent>
                </DropdownMenu>
              )}
            </div>
            {working && shown?.phase && (
              <p role="status" className="pt-1 text-xs text-muted-foreground">
                {engineMsg(`local_engine.git.phase.${shown.phase}`)}
              </p>
            )}
            {shown?.output && !shown.done && (
              <pre dir="ltr" className="overflow-x-auto pt-1 font-mono text-xs text-muted-foreground">
                {shown.output}
              </pre>
            )}
            {shown?.failure && (
              <p role="alert" className="pt-1 text-xs break-words text-destructive">
                {shown.failure}
              </p>
            )}
            {shown?.done && (
              <p role="status" className="pt-1 text-xs text-muted-foreground">
                {madeNothing ? msg("nested_commit.nothing") : engineMsg("local_engine.git.done")}
                {chosen?.submodule && shown.done.commit && (
                  <>
                    {" "}
                    {msg("nested_commit.main_too")}{" "}
                    <button
                      type="button"
                      className="cursor-pointer text-foreground underline underline-offset-4"
                      onClick={() => pick("")}
                    >
                      {msg("nested_commit.go_main")}
                    </button>
                  </>
                )}
              </p>
            )}
          </div>
        </div>
      )}
      <EngineLinkedPulls
        chatId={chatId}
        adding={adding}
        onAdded={() => setAdding(false)}
        onOpen={onOpenPull}
      />
      {asks && status && (
        <EngineCommitDialog
          action={asks}
          status={status}
          {...(many ? { repository: chosen?.path || chosen?.name } : {})}
          onRun={start}
          onClose={() => setAsks(null)}
        />
      )}
      {publishing && (
        <EnginePublishDialog
          chatId={chatId}
          repository={publishing}
          onClose={() => setPublishing(null)}
        />
      )}
    </>
  );
}
