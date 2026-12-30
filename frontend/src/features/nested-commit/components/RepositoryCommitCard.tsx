"use client";

import { useState } from "react";

import { screenText } from "@/shared/lib/screen-texts";
import { BusyLabel } from "@/shared/ui/spinner";
import { CaretDown, Check, DotsThree, GitBranch } from "@/shared/ui/icons";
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
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { onlyChoice, stepsOf } from "../lib/steps";
import type { CommitRequest, CommitRun, CommitStep, RepositoryStatus } from "../types";
import { CommitDialog } from "./CommitDialog";

interface RepositoryCommitCardProps {
  /** The main repository first, then the nested ones. Null while they load, or when that failed. */
  repositories: RepositoryStatus[] | null;
  /** The name of the folder, for the main repository. */
  folder: string;
  run?: CommitRun | null;
  failed?: boolean;
  retrying?: boolean;
  onRetry: () => void;
  onRun: (request: CommitRequest) => void;
}

const LINE = "pt-2 text-xs";

/** Commit and push in one repository of the folder: first the repository, then the action. */
export function RepositoryCommitCard({
  repositories,
  folder,
  run = null,
  failed = false,
  retrying = false,
  onRetry,
  onRun,
}: RepositoryCommitCardProps) {
  const text = screenText("nested_commit");
  const [picked, setPicked] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"commit" | "commit_push" | null>(null);

  if (failed)
    return (
      <div className="px-4 py-1">
        <InlineErrorRow
          message={text("failed_load")}
          action={<RetryIconButton label={text("retry")} loading={retrying} onClick={onRetry} />}
        />
      </div>
    );
  if (!repositories)
    return (
      <SkeletonStatus className="px-4 py-1">
        <div className="flex items-center gap-2 rounded-lg border border-border bg-card px-3 py-2 text-sm">
          <span className="min-w-0 flex-1">
            <TextBone>{text("choose")}</TextBone>
          </span>
          <Bone className="h-6 w-24" />
        </div>
      </SkeletonStatus>
    );

  const nameOf = (repository: RepositoryStatus) => repository.path || folder;
  const chosen = repositories.find(({ path }) => path === (picked ?? onlyChoice(repositories)));
  const steps = chosen ? stepsOf(chosen) : [];
  const [first, ...others] = steps;
  const working = run?.state === "working";
  // The result of an action stays with its repository when the user looks at another one.
  const shown = run && run.repository === chosen?.path ? run : null;
  const main = repositories.find(({ path }) => path === "");
  const start = (step: CommitStep) => {
    // Hold the choice: after the action another repository can become the only one with changes.
    setPicked(chosen?.path ?? null);
    if (step === "push") onRun({ repository: chosen?.path ?? "", step });
    else setDialog(step);
  };
  const facts = (repository: RepositoryStatus) =>
    [
      repository.files.length > 0 && text("changed", { count: repository.files.length }),
      repository.ahead > 0 && text("ahead", { count: repository.ahead }),
    ]
      .filter(Boolean)
      .join(" · ") || text("clean");

  if (!chosen && repositories.every((repository) => stepsOf(repository).length === 0))
    return (
      <div className="px-4 py-1">
        <p className="flex items-center gap-1.5 rounded-lg border border-border bg-card px-3 py-2 text-sm text-muted-foreground">
          <GitBranch className="size-4 shrink-0" aria-hidden="true" />
          {text("nothing")}
        </p>
      </div>
    );

  return (
    <div className="px-4 py-1">
      <div className="rounded-lg border border-border bg-card px-3 py-2 text-sm">
        <div className="flex items-center gap-2">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2">
            <DropdownMenu>
              <DropdownMenuTrigger asChild disabled={working}>
                <button
                  type="button"
                  aria-label={
                    chosen ? text("repository_is", { name: nameOf(chosen) }) : text("choose")
                  }
                  className="press flex min-w-0 max-w-full cursor-pointer items-center gap-1.5 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-default pointer-coarse:min-h-11"
                >
                  <GitBranch className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                  {chosen ? (
                    <bdi dir="ltr" className="truncate font-medium">
                      {nameOf(chosen)}
                    </bdi>
                  ) : (
                    <span className="truncate">{text("choose")}</span>
                  )}
                  <CaretDown className="size-3 shrink-0 text-muted-foreground" aria-hidden="true" />
                </button>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                align="start"
                className="max-h-80 w-80 max-w-[calc(100vw-2rem)] overflow-y-auto"
              >
                {repositories.map((repository) => (
                  <DropdownMenuItem
                    key={repository.path}
                    aria-current={repository === chosen || undefined}
                    onSelect={() => setPicked(repository.path)}
                  >
                    <span className="min-w-0 flex-1">
                      <span dir="ltr" className="block truncate text-start rtl:text-right">
                        {nameOf(repository)}
                      </span>
                      <span className="block text-xs text-muted-foreground">
                        {[
                          text(
                            repository.path === ""
                              ? "main"
                              : repository.submodule
                                ? "submodule"
                                : "nested",
                          ),
                          facts(repository),
                        ].join(" · ")}
                      </span>
                    </span>
                    {repository === chosen && <Check className="size-4" aria-hidden="true" />}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
            <span className="min-w-0 truncate text-xs text-muted-foreground">
              {chosen && (
                <>
                  {chosen.branch ? <bdi dir="ltr">{chosen.branch}</bdi> : text("no_branch")}
                  {" · "}
                  {facts(chosen)}
                </>
              )}
            </span>
          </div>
          {first && (
            <Button size="xs" disabled={working} onClick={() => start(first)}>
              <BusyLabel busy={working} name={`git-${first}`}>
                {text(first)}
              </BusyLabel>
            </Button>
          )}
          {others.length > 0 && (
            <DropdownMenu>
              <TooltipButton tooltip={text("more")}>
                <DropdownMenuTrigger asChild>
                  <Button
                    size="icon-xs"
                    variant="ghost"
                    disabled={working}
                    aria-label={text("more")}
                  >
                    <DotsThree aria-hidden="true" />
                  </Button>
                </DropdownMenuTrigger>
              </TooltipButton>
              <DropdownMenuContent align="end">
                {others.map((step) => (
                  <DropdownMenuItem key={step} onSelect={() => start(step)}>
                    {text(step)}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </div>
        {shown?.state === "working" && (
          <p role="status" className={`${LINE} text-muted-foreground`}>
            {text(`phase_${shown.phase}`)}
          </p>
        )}
        {shown?.state === "done" && (
          <p role="status" className={`${LINE} text-muted-foreground`}>
            {text(`done_${shown.step}`)}{" "}
            {chosen?.submodule && shown.step !== "push" && main && (
              <>
                {text("main_too")}{" "}
                <button
                  type="button"
                  className="cursor-pointer text-foreground underline underline-offset-4"
                  onClick={() => setPicked("")}
                >
                  {text("go_main")}
                </button>
              </>
            )}
          </p>
        )}
        {shown?.state === "failed" && (
          <div role="alert" className={LINE}>
            <p className="text-destructive">{text("failed")}</p>
            {shown.output && (
              <pre
                dir="ltr"
                className="max-h-32 overflow-auto pt-1 font-mono text-xs text-muted-foreground"
              >
                {shown.output}
              </pre>
            )}
          </div>
        )}
      </div>
      {dialog && chosen && (
        <CommitDialog
          step={dialog}
          repository={chosen}
          name={nameOf(chosen)}
          onClose={() => setDialog(null)}
          onRun={(request) => {
            setDialog(null);
            onRun(request);
          }}
        />
      )}
    </div>
  );
}
