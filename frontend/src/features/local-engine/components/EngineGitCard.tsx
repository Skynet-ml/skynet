"use client";

import * as React from "react";

import { DotsThree, GitBranch } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { BusyLabel, Spinner } from "@/shared/ui/spinner";

import { engineCall, engineWatch, openEngineSession } from "../lib/client";
import type { GitPhase, GitRunEvent, GitStatus } from "../lib/files-types";
import { gitSteps, makesCommit, type GitStep } from "../lib/git-actions";
import { engineMsg } from "../lib/text";
import { useWorktreeProgress } from "../lib/workspace";
import { EngineCommitDialog, type GitRunInput } from "./EngineCommitDialog";
import { EngineLinkedPulls, failureText } from "./EngineLinkedPulls";

/** Lines of a Git hook that stay on the screen. */
const HOOK_LINES = 8;

interface Run {
  step: GitStep;
  phase: GitPhase | null;
  output: string;
  failure: string | null;
  done: Extract<GitRunEvent, { type: "done" }> | null;
}

/**
 * Commit, push, pull and pull request of an engine chat's folder, and the pull requests that the chat follows.
 *
 * The caller keys it with the chat, so another chat starts empty.
 */
export function EngineGitCard({ chatId }: { chatId: string }) {
  const [status, setStatus] = React.useState<GitStatus | null>(null);
  const [run, setRun] = React.useState<Run | null>(null);
  const [asks, setAsks] = React.useState<Exclude<GitStep, "pull" | "init"> | null>(null);
  const [adding, setAdding] = React.useState(false);
  const setup = useWorktreeProgress(chatId);
  const leave = React.useRef<() => void>(() => undefined);

  React.useEffect(
    () =>
      engineWatch<GitStatus>("git", "watchStatus", [chatId], setStatus, (error) => {
        // Old numbers must not offer an action after the folder or the engine is gone.
        if (error.code !== "disconnected") setStatus(null);
      }),
    [chatId],
  );
  // The action goes on without this card: a stop in the middle can leave a commit without its push.
  React.useEffect(() => () => leave.current(), []);

  const change = (part: Partial<Run>) => setRun((now) => now && { ...now, ...part });
  const begin = (step: GitStep) =>
    setRun({ step, phase: null, output: "", failure: null, done: null });

  const start = (input: GitRunInput) => {
    setAsks(null);
    begin(input.action);
    let over = false;
    const session = openEngineSession<GitRunEvent>(
      "git",
      "run",
      [{ chatId, ...input }],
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
      await engineCall("git", step, chatId);
      setRun(null);
    } catch (error) {
      change({ failure: failureText(error) });
    }
  };
  const choose = (step: GitStep) => {
    if (step === "pull" || step === "init") void simple(step);
    else if (makesCommit(step) || status?.isDefaultBranch) setAsks(step);
    else start({ action: step, ...(status?.branch ? { expectedBranch: status.branch } : {}) });
  };

  const working = run !== null && run.failure === null && run.done === null;
  const steps = status ? gitSteps(status) : [];
  const [first, ...others] = steps;
  const pull = run?.done?.pullRequest ?? status?.remote?.pullRequest ?? null;
  const { ahead = 0, behind = 0 } = status?.remote ?? {};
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
      {status && (
        <div className="px-4 py-1">
          <div className="rounded-lg border border-border bg-card px-3 py-2 text-sm">
            <div className="flex items-center gap-2">
              <GitBranch className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              <div className="min-w-0 flex-1 truncate">
                {status.branch ? (
                  <bdi dir="ltr">{status.branch}</bdi>
                ) : (
                  engineMsg(
                    status.isRepository
                      ? "local_engine.git.no_branch"
                      : "local_engine.git.no_repository",
                  )
                )}
                {status.isRepository && (
                  <span className="text-xs text-muted-foreground">
                    {" "}
                    {[
                      status.files.length > 0 &&
                        engineMsg("local_engine.git.changed", { count: status.files.length }),
                      ahead > 0 && engineMsg("local_engine.git.ahead", { count: ahead }),
                      behind > 0 && engineMsg("local_engine.git.behind", { count: behind }),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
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
                <Button size="xs" disabled={working} onClick={() => choose(first)}>
                  <BusyLabel busy={working} name={`engine-git-${run?.step ?? first}`}>
                    {engineMsg(`local_engine.git.${first}`)}
                  </BusyLabel>
                </Button>
              )}
              {status.isRepository && (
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
                      <DropdownMenuItem key={step} onSelect={() => choose(step)}>
                        {engineMsg(`local_engine.git.${step}`)}
                      </DropdownMenuItem>
                    ))}
                    <DropdownMenuItem onSelect={() => setAdding(true)}>
                      {engineMsg("local_engine.pulls.link")}
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              )}
            </div>
            {working && run.phase && (
              <p role="status" className="pt-1 text-xs text-muted-foreground">
                {engineMsg(`local_engine.git.phase.${run.phase}`)}
              </p>
            )}
            {run?.output && !run.done && (
              <pre dir="ltr" className="overflow-x-auto pt-1 font-mono text-xs text-muted-foreground">
                {run.output}
              </pre>
            )}
            {run?.failure && (
              <p role="alert" className="pt-1 text-xs break-words text-destructive">
                {run.failure}
              </p>
            )}
            {run?.done && (
              <p role="status" className="pt-1 text-xs text-muted-foreground">
                {engineMsg("local_engine.git.done")}
              </p>
            )}
          </div>
        </div>
      )}
      <EngineLinkedPulls chatId={chatId} adding={adding} onAdded={() => setAdding(false)} />
      {asks && status && (
        <EngineCommitDialog
          action={asks}
          status={status}
          onRun={start}
          onClose={() => setAsks(null)}
        />
      )}
    </>
  );
}
