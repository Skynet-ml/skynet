"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { PullRequestsApi } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { pullReference } from "@/shared/lib/pull-links";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { BusyLabel } from "@/shared/ui/spinner";

import { projectOf, type ChatWorkspace } from "../lib/chat-workspace";
import { inWorktree } from "../lib/worktrees";

const TYPING_PAUSE_MS = 450;

type Pull = Awaited<ReturnType<PullRequestsApi["resolve"]>>;
type Place = Parameters<PullRequestsApi["prepare"]>[0]["workspace"];
/** What the engine said about one reference. */
type Answer = { reference: string } & ({ pull: Pull } | { error: string });

const STATES = {
  open: "agent.worktree.pull.state.open",
  closed: "agent.worktree.pull.state.closed",
  merged: "agent.worktree.pull.state.merged",
} as const;

const reasonOf = (error: unknown, fallback: string) =>
  error instanceof Error && error.message ? error.message : fallback;

/**
 * Gets the branch of a pull request for a new chat.
 *
 * Args:
 *   value: The project of the chat.
 *   start: What the user typed before the dialog opened.
 *   onChange: Called with the place of the chat when the branch is there.
 *   onClose: Called when the dialog closes.
 */
export function PullRequestCheckoutDialog({
  value,
  folder,
  start,
  onChange,
  onClose,
}: {
  value: ChatWorkspace;
  folder: string;
  start: string;
  onChange: (workspace: ChatWorkspace) => void;
  onClose: () => void;
}) {
  const id = React.useId();
  const [text, setText] = React.useState(start);
  const [answer, setAnswer] = React.useState<Answer | null>(null);
  const [round, setRound] = React.useState(0);
  const [busy, setBusy] = React.useState<Place | null>(null);
  const [failure, setFailure] = React.useState<string | null>(null);
  const closed = React.useRef(false);
  React.useEffect(() => {
    closed.current = false;
    return () => {
      closed.current = true;
    };
  }, []);

  const reference = pullReference(text);
  React.useEffect(() => {
    if (!reference) return;
    let gone = false;
    const show = (next: Answer) => {
      if (!gone) setAnswer(next);
    };
    const timer = setTimeout(() => {
      engineCall<Pull>("pullRequests", "resolve", folder, reference).then(
        (pull) => show({ reference, pull }),
        (error: unknown) =>
          show({ reference, error: reasonOf(error, msg("agent.worktree.pull.not_found")) }),
      );
    }, TYPING_PAUSE_MS);
    return () => {
      gone = true;
      clearTimeout(timer);
    };
  }, [folder, reference, round]);

  const current = answer && answer.reference === reference ? answer : null;
  const pull = current && "pull" in current ? current.pull : null;
  const problem = failure ?? (current && "error" in current ? current.error : null);

  const checkOut = async (workspace: Place) => {
    if (!pull || busy) return;
    setBusy(workspace);
    setFailure(null);
    try {
      const { branch, worktreePath, onHead } = await engineCall<
        Awaited<ReturnType<PullRequestsApi["prepare"]>>
      >("pullRequests", "prepare", { folder, reference: pull.url, workspace });
      if (!onHead) toast.warning(msg("agent.worktree.pull.behind"));
      if (closed.current) return;
      onChange({
        ...(worktreePath
          ? inWorktree(value, { path: worktreePath, branch })
          : { ...projectOf(value), envMode: "local" as const }),
        pullRequest: pull.url,
      });
      onClose();
    } catch (error) {
      if (closed.current) return;
      setFailure(reasonOf(error, msg("agent.worktree.pull.failed")));
      setBusy(null);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="w-[min(30rem,92vw)] max-w-[min(30rem,92vw)] sm:max-w-lg">
        <DialogTitleRow
          title={msg("agent.worktree.pull.title")}
          description={msg("agent.worktree.pull.description")}
        />
        <form
          className="flex min-w-0 flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            void checkOut("new-worktree");
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-pull`}>{msg("agent.worktree.pull.label")}</Label>
            <Input
              id={`${id}-pull`}
              dir="ltr"
              autoFocus
              autoComplete="off"
              spellCheck={false}
              disabled={busy !== null}
              value={text}
              placeholder="https://github.com/owner/repository/pull/42, #42"
              onChange={(event) => {
                setText(event.target.value);
                setFailure(null);
              }}
            />
          </div>
          <div aria-live="polite" className="min-w-0 text-xs text-muted-foreground">
            {pull ? (
              <div className="rounded-lg border border-border/60 px-3 py-2">
                <bdi className="block truncate text-sm text-foreground">{pull.title}</bdi>
                <span className="flex min-w-0 items-center gap-2">
                  <bdi dir="ltr" className="min-w-0 truncate font-mono text-[0.6875rem]">
                    {`#${pull.number} · ${pull.headBranch} → ${pull.baseBranch}`}
                  </bdi>
                  <span className="shrink-0">{msg(STATES[pull.state])}</span>
                </span>
              </div>
            ) : reference ? (
              !current && msg("agent.worktree.pull.looking")
            ) : (
              text.trim() && msg("agent.worktree.pull.invalid")
            )}
          </div>
          {problem && (
            <InlineErrorRow
              message={problem}
              action={
                // After a failed checkout the buttons below try again.
                !failure && (
                  <RetryIconButton
                    type="button"
                    label={msg("agent.changes.retry")}
                    onClick={() => {
                      setAnswer(null);
                      setRound((n) => n + 1);
                    }}
                  />
                )
              }
            />
          )}
          <DialogFooter>
            <Button type="button" variant="ghost" disabled={busy !== null} onClick={onClose}>
              {msg("shared.agent.cancel")}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={!pull || busy !== null}
              onClick={() => void checkOut("folder")}
            >
              <BusyLabel busy={busy === "folder"} name="pull-checkout">{msg("agent.worktree.pull.here")}</BusyLabel>
            </Button>
            <Button type="submit" disabled={!pull || busy !== null}>
              <BusyLabel busy={busy === "new-worktree"} name="pull-checkout">
                {msg("agent.worktree.pull.worktree")}
              </BusyLabel>
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
