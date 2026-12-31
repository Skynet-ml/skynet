"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { ProjectsApi, SettleAction } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { BusyLabel } from "@/shared/ui/spinner";

type Actions = Awaited<ReturnType<ProjectsApi["settleActions"]>>;

/** One command to run when a chat is done. An empty command takes the action away. */
function CommandRow({
  label,
  hint,
  action,
  folder,
  onSaved,
}: {
  label: string;
  hint?: string;
  action: SettleAction | null;
  /** The project. Without it, the command is for all projects. */
  folder?: string;
  onSaved: () => Promise<unknown>;
}) {
  const id = React.useId();
  const saved = action?.command ?? "";
  const [draft, setDraft] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const command = (draft ?? saved).trim();

  const save = async () => {
    setBusy(true);
    try {
      await engineCall("projects", "setSettleAction", {
        ...(folder !== undefined && { folder }),
        action: command
          ? { id: action?.id ?? "when-done", name: action?.name ?? msg("project_actions.when_done"), command }
          : null,
      });
      await onSaved();
      setDraft(null);
    } catch {
      toast.error(msg("project_actions.save_failed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      className="space-y-1.5"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      <Label htmlFor={id}>{label}</Label>
      <div className="flex items-center gap-2">
        <Input
          id={id}
          dir="ltr"
          className="min-w-0 flex-1 font-mono"
          value={draft ?? saved}
          disabled={busy}
          maxLength={4000}
          spellCheck={false}
          autoCapitalize="off"
          autoCorrect="off"
          aria-describedby={hint ? `${id}-hint` : undefined}
          onChange={(event) => setDraft(event.target.value)}
        />
        <Button
          type="submit"
          variant="outline"
          size="sm"
          disabled={busy || command === saved}
          aria-label={`${msg("project_actions.save")}: ${label}`}
        >
          <BusyLabel busy={busy} name="settle-action-save">
            {msg("project_actions.save")}
          </BusyLabel>
        </Button>
      </div>
      {hint && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {hint}
        </p>
      )}
    </form>
  );
}

/** The command that runs in a chat's worktree when the chat is done: for this project, and for all projects. */
export function SettleActions({ project }: { project: string }) {
  const read = React.useCallback(() => engineCall<Actions>("projects", "settleActions", project), [project]);
  const { data, failed, reload } = useEngineRead(read);
  if (!data && !failed) return null;
  return (
    <section className="space-y-3 border-t border-border pt-4">
      <div className="space-y-1">
        <h3 className="text-sm! font-medium!">{msg("project_actions.when_done")}</h3>
        <p className="text-xs text-muted-foreground">{msg("project_actions.when_done_more")}</p>
      </div>
      {!data ? (
        <InlineErrorRow
          message={msg("project_actions.when_done_failed")}
          action={
            <RetryIconButton label={msg("settings.notifications.retry")} onClick={() => void reload()} />
          }
        />
      ) : (
        <>
          <CommandRow
            label={msg("project_actions.when_done_project")}
            action={data.project}
            folder={project}
            onSaved={reload}
          />
          <CommandRow
            label={msg("project_actions.when_done_everywhere")}
            hint={data.project ? msg("project_actions.when_done_replaced") : undefined}
            action={data.everywhere}
            onSaved={reload}
          />
        </>
      )}
    </section>
  );
}
