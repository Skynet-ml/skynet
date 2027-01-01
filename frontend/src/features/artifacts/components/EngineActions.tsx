"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { SettleAction, SetupAction } from "@/features/local-engine/types";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { BusyLabel } from "@/shared/ui/spinner";

type Action = SettleAction & Partial<SetupAction>;
interface Actions {
  project: Action | null;
  everywhere: Action | null;
}

const KINDS = {
  settle: {
    read: "settleActions",
    save: "setSettleAction",
    id: "when-done",
    title: "project_actions.when_done",
    more: "project_actions.when_done_more",
    failed: "project_actions.when_done_failed",
  },
  setup: {
    read: "setupActions",
    save: "setSetupAction",
    id: "setup",
    title: "project_actions.setup",
    more: "project_actions.setup_more",
    failed: "project_actions.setup_failed",
  },
} as const;
type Kind = keyof typeof KINDS;

/** One command that the engine runs for a chat. An empty command takes the action away. */
function CommandRow({
  kind,
  label,
  hint,
  action,
  folder,
  onSaved,
}: {
  kind: Kind;
  label: string;
  hint?: string;
  action: Action | null;
  /** The project. Without it, the command is for all projects. */
  folder?: string;
  onSaved: () => Promise<unknown>;
}) {
  const id = React.useId();
  const saved = action?.command ?? "";
  const [draft, setDraft] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const command = (draft ?? saved).trim();
  const savedWaits = action?.waits ?? false;
  const [waitsDraft, setWaitsDraft] = React.useState<boolean | null>(null);
  const waits = waitsDraft ?? savedWaits;
  const same = command === saved && (!command || waits === savedWaits);

  const may = usePairedMay(
    kind === "setup"
      ? "POST /local/engine/v1/projects/setSetupAction"
      : "POST /local/engine/v1/projects/setSettleAction",
  );
  const save = async () => {
    setBusy(true);
    try {
      await engineCall("projects", KINDS[kind].save, {
        ...(folder !== undefined && { folder }),
        action: command
          ? {
              id: action?.id ?? KINDS[kind].id,
              name: action?.name ?? msg(KINDS[kind].title),
              command,
              ...(kind === "setup" && { waits }),
            }
          : null,
      });
      await onSaved();
      setDraft(null);
      setWaitsDraft(null);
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
          disabled={busy || !may}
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
          disabled={busy || !may || same}
          aria-label={`${msg("project_actions.save")}: ${label}`}
        >
          <BusyLabel busy={busy} name="settle-action-save">
            {msg("project_actions.save")}
          </BusyLabel>
        </Button>
      </div>
      {kind === "setup" && command && (
        <div className="flex items-center gap-2">
          <Switch id={`${id}-waits`} checked={waits} disabled={busy || !may} onCheckedChange={setWaitsDraft} />
          <Label htmlFor={`${id}-waits`} className="font-normal">
            {msg("project_actions.setup_waits")}
          </Label>
        </div>
      )}
      {hint && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {hint}
        </p>
      )}
    </form>
  );
}

/** The command that runs in a chat's worktree when the chat is done, or when the worktree is new: for this project, and for all projects. */
export function EngineActions({ project, kind }: { project: string; kind: Kind }) {
  const title = React.useId();
  const texts = KINDS[kind];
  const read = React.useCallback(
    () => engineCall<Actions>("projects", texts.read, project),
    [project, texts],
  );
  const { data, failed, reload } = useEngineRead(read);
  if (!data && !failed) return null;
  return (
    <section aria-labelledby={title} className="space-y-3 border-t border-border pt-4">
      <div className="space-y-1">
        <h3 id={title} className="text-sm! font-medium!">
          {msg(texts.title)}
        </h3>
        <p className="text-xs text-muted-foreground">{msg(texts.more)}</p>
      </div>
      {!data ? (
        <InlineErrorRow
          message={msg(texts.failed)}
          action={
            <RetryIconButton label={msg("settings.notifications.retry")} onClick={() => void reload()} />
          }
        />
      ) : (
        <>
          <CommandRow
            kind={kind}
            label={msg("project_actions.when_done_project")}
            action={data.project}
            folder={project}
            onSaved={reload}
          />
          <CommandRow
            kind={kind}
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
