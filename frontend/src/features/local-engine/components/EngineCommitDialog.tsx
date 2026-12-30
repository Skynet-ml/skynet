"use client";

import * as React from "react";

import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Switch } from "@/shared/ui/primitives/switch";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { SelectCheckbox } from "@/shared/ui/select-checkbox";
import { msg } from "@/shared/lib/messages";

import type { GitAction, GitStatus } from "../lib/files-types";
import { makesCommit } from "../lib/git-actions";
import { engineMsg } from "../lib/text";

export interface GitRunInput {
  repository?: string;
  action: GitAction;
  message?: string;
  newBranch?: boolean;
  expectedBranch?: string;
  files?: string[];
}

/**
 * The questions before a commit, or before a push to the default branch.
 *
 * The caller mounts it for each question, so every one starts empty.
 *
 * Args:
 *   action: What starts after the user agrees.
 *   status: The state of the repository now.
 *   repository: The name to show when the folder has more than one repository.
 */
export function EngineCommitDialog({
  action,
  status,
  repository,
  onRun,
  onClose,
}: {
  action: GitAction;
  status: GitStatus;
  repository?: string;
  onRun: (input: GitRunInput) => void;
  onClose: () => void;
}) {
  const [message, setMessage] = React.useState("");
  const [left, setLeft] = React.useState<ReadonlySet<string>>(new Set());
  const [newBranch, setNewBranch] = React.useState(status.isDefaultBranch);
  // The dialog names a branch, so another branch in the folder must not get the work.
  const [branch] = React.useState(status.branch);
  const ids = React.useId();
  const commits = makesCommit(action);
  const chosen = status.files.filter((file) => !left.has(file.path));
  const all = chosen.length === status.files.length;
  const toggle = (path: string) =>
    setLeft((before) => {
      const next = new Set(before);
      if (!next.delete(path)) next.add(path);
      return next;
    });
  const run = () =>
    onRun({
      action,
      ...(branch ? { expectedBranch: branch } : {}),
      ...(commits && message.trim() ? { message: message.trim() } : {}),
      ...(commits && newBranch ? { newBranch: true } : {}),
      ...(commits && !all ? { files: chosen.map((file) => file.path) } : {}),
    });
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogTitleRow
          title={engineMsg(`local_engine.git.${action}`)}
          description={
            repository ? (
              <>
                {msg("nested_commit.repository")} <bdi>{repository}</bdi>
                {" · "}
                {branch ? (
                  <>
                    {msg("nested_commit.branch")} <bdi dir="ltr">{branch}</bdi>
                  </>
                ) : (
                  msg("nested_commit.no_branch")
                )}
              </>
            ) : branch
              ? engineMsg(
                  status.isDefaultBranch
                    ? "local_engine.git.on_default_branch"
                    : "local_engine.git.on_branch",
                  { branch },
                )
              : engineMsg("local_engine.git.no_branch")
          }
        />
        {commits && (
          <div className="flex min-h-0 flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <label htmlFor={`${ids}-message`} className="text-sm font-medium">
                {engineMsg("local_engine.git.message")}
              </label>
              <Textarea
                id={`${ids}-message`}
                dir="auto"
                rows={3}
                value={message}
                onChange={(event) => setMessage(event.target.value)}
                aria-describedby={`${ids}-hint`}
              />
              <p id={`${ids}-hint`} className="text-xs text-muted-foreground">
                {engineMsg("local_engine.git.message_hint")}
              </p>
            </div>
            <div className="flex flex-col gap-1.5">
              <div className="flex items-center gap-2 text-sm font-medium">
                <SelectCheckbox
                  checked={all}
                  indeterminate={!all && chosen.length > 0}
                  onToggle={() =>
                    setLeft(all ? new Set(status.files.map((file) => file.path)) : new Set())
                  }
                  ariaLabel={engineMsg("local_engine.git.all_files")}
                />
                {engineMsg("local_engine.git.files", {
                  count: chosen.length,
                  total: status.files.length,
                })}
              </div>
              <ul className="max-h-48 overflow-y-auto rounded-lg border border-border">
                {status.files.map((file) => (
                  <li key={file.path} className="flex items-center gap-2 px-2 py-1 text-sm">
                    <SelectCheckbox
                      checked={!left.has(file.path)}
                      onToggle={() => toggle(file.path)}
                      ariaLabel={file.path}
                    />
                    <bdi dir="ltr" className="min-w-0 flex-1 truncate font-mono text-xs">
                      {file.path}
                    </bdi>
                    <bdi dir="ltr" className="shrink-0 text-xs text-muted-foreground tabular-nums">
                      {`+${file.added} -${file.removed}`}
                    </bdi>
                  </li>
                ))}
              </ul>
            </div>
            {branch && (
              <div className="flex items-center justify-between gap-3 text-sm">
                <span id={`${ids}-branch`}>
                  {engineMsg("local_engine.git.new_branch")}
                  {repository && status.isDefaultBranch && (
                    <span className="block text-xs text-muted-foreground">
                      {msg("nested_commit.on_default", { branch })}
                    </span>
                  )}
                </span>
                <Switch
                  checked={newBranch}
                  onCheckedChange={setNewBranch}
                  aria-labelledby={`${ids}-branch`}
                />
              </div>
            )}
            {repository && !branch && (
              <p className="text-xs text-muted-foreground">{msg("nested_commit.no_branch_help")}</p>
            )}
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            {msg("submit.agentic_ide.review.cancel")}
          </Button>
          <Button onClick={run} disabled={commits && chosen.length === 0}>
            {engineMsg(`local_engine.git.${action}`)}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
