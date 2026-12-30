"use client";

import { useId, useState } from "react";

import { screenText } from "@/shared/lib/screen-texts";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Switch } from "@/shared/ui/primitives/switch";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { SelectCheckbox } from "@/shared/ui/select-checkbox";
import type { CommitRequest, RepositoryStatus } from "../types";

/** The message, the files and the branch of a commit in the chosen repository. */
export function CommitDialog({
  step,
  repository,
  name,
  onRun,
  onClose,
}: {
  step: "commit" | "commit_push";
  repository: RepositoryStatus;
  name: string;
  onRun: (request: CommitRequest) => void;
  onClose: () => void;
}) {
  const text = screenText("nested_commit");
  const id = useId();
  const { files, branch, defaultBranch = false } = repository;
  const [message, setMessage] = useState("");
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const [newBranch, setNewBranch] = useState(defaultBranch);
  const chosen = files.filter(({ path }) => !left.has(path));
  const toggle = (path: string) => {
    const next = new Set(left);
    if (!next.delete(path)) next.add(path);
    setLeft(next);
  };
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogTitleRow
          title={text(step)}
          description={
            <>
              {text("repository")} <bdi dir="ltr">{name}</bdi>
              {" · "}
              {branch ? (
                <>
                  {text("branch")} <bdi dir="ltr">{branch}</bdi>
                </>
              ) : (
                text("no_branch")
              )}
            </>
          }
        />
        <div className="space-y-1.5">
          <label htmlFor={`${id}-message`} className="text-sm font-medium">
            {text("message")}
          </label>
          <Textarea
            id={`${id}-message`}
            dir="auto"
            rows={3}
            value={message}
            aria-describedby={`${id}-hint`}
            onChange={(event) => setMessage(event.target.value)}
          />
          <p id={`${id}-hint`} className="text-xs text-muted-foreground">
            {text("message_hint")}
          </p>
        </div>
        <div className="min-w-0 space-y-2">
          <div className="flex items-center gap-2 px-3 text-sm">
            <SelectCheckbox
              checked={chosen.length === files.length}
              indeterminate={chosen.length > 0 && chosen.length < files.length}
              ariaLabel={text("all_files")}
              onToggle={() =>
                setLeft(
                  chosen.length === files.length
                    ? new Set(files.map(({ path }) => path))
                    : new Set(),
                )
              }
            />
            {text("files", { count: chosen.length, total: files.length })}
          </div>
          <ul className="max-h-48 overflow-y-auto border border-border">
            {files.map(({ path, added, removed }) => (
              <li
                key={path}
                className="flex min-h-8 items-center gap-2 px-3 py-1 text-xs pointer-coarse:min-h-11"
              >
                <SelectCheckbox
                  checked={!left.has(path)}
                  ariaLabel={path}
                  onToggle={() => toggle(path)}
                />
                <span
                  dir="ltr"
                  title={path}
                  className="min-w-0 flex-1 truncate font-mono rtl:text-right"
                >
                  {path}
                </span>
                <span dir="ltr" className="shrink-0 text-muted-foreground tabular-nums">
                  +{added} -{removed}
                </span>
              </li>
            ))}
          </ul>
        </div>
        {branch !== null && (
          <div className="flex items-center justify-between gap-4 text-sm">
            <label htmlFor={`${id}-branch`} className="min-w-0 cursor-pointer">
              {text("new_branch")}
              {defaultBranch && (
                <span className="block text-xs text-muted-foreground">
                  {text("on_default", { branch })}
                </span>
              )}
            </label>
            <Switch id={`${id}-branch`} checked={newBranch} onCheckedChange={setNewBranch} />
          </div>
        )}
        {branch === null && (
          <p className="text-xs text-muted-foreground">{text("no_branch_help")}</p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            {text("cancel")}
          </Button>
          <Button
            disabled={chosen.length === 0}
            onClick={() =>
              onRun({
                repository: repository.path,
                step,
                message: message.trim() || undefined,
                files: chosen.map(({ path }) => path),
                newBranch,
              })
            }
          >
            {text(step)}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
