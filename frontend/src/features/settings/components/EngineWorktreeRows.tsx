"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { LayoutCommand, WorktreeSettings as EngineSettings } from "@/features/local-engine/types";
import { ManagedNote, useManagedPolicy } from "@/features/managed-policy";
import type { WorktreeSettings } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { GitBranch, Terminal } from "@/shared/ui/icons";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { PairedFields } from "@/shared/ui/paired-may";

import { useEngineSetting } from "../hooks/use-engine-setting";
import { EngineLoadFailed } from "./EngineLoadFailed";
import { PrefSelect } from "./PrefRows";

type Submodules = NonNullable<EngineSettings["submodules"]> | "project";

/**
 * The submodules of a new worktree. The engine makes the worktrees of its chats, so it also gets the
 * folder and the start point of `settings`; Skynet's own choice wins when the two differ.
 */
export function EngineWorktreeRows({ settings }: { settings: WorktreeSettings }) {
  const engine = useEngineSetting<EngineSettings>("worktrees", "settings");
  const { value, change } = engine;
  const may = usePairedMay("POST /local/engine/v1/worktrees/changeSettings");
  const { worktrees_directory: directory, start_from_origin: startFromRemote } = settings;
  const sent = React.useRef("");
  React.useEffect(() => {
    if (!value || !may) return;
    const patch = { directory, startFromRemote };
    // Each choice goes out once: the engine can refuse a folder, and must not get it again and again.
    const key = JSON.stringify(patch);
    if (sent.current === key) return;
    sent.current = key;
    if (value.directory === directory && value.startFromRemote === startFromRemote) return;
    void change({ ...value, ...patch }, () => engineCall("worktrees", "changeSettings", patch));
  }, [value, may, directory, startFromRemote, change]);
  if (!engine.shown) return null;
  if (engine.failed)
    return <EngineLoadFailed busy={engine.refreshing} onRetry={() => void engine.reload()} />;
  return (
    <PairedFields call="POST /local/engine/v1/worktrees/changeSettings">
      <PrefSelect<Submodules>
        icon={GitBranch}
        label={msg("settings.worktrees.submodules")}
        description={msg("settings.worktrees.submodules.description")}
        value={value && (value.submodules ?? "project")}
        options={[
          { value: "project", label: msg("settings.worktrees.submodules.project") },
          { value: "recursive", label: msg("settings.worktrees.submodules.all") },
          { value: "top-level", label: msg("settings.worktrees.submodules.top") },
          { value: "none", label: msg("settings.worktrees.submodules.none") },
        ]}
        onChange={(picked) => {
          const submodules = picked === "project" ? null : picked;
          void change({ ...value!, submodules }, () =>
            engineCall("worktrees", "changeSettings", { submodules }),
          );
        }}
      />
    </PairedFields>
  );
}

/** The commands of a project's t3.json that make and remove its worktrees. Nothing without such commands. */
export function LayoutCommandRows({ folder }: { folder: string }) {
  const read = React.useCallback(
    () => engineCall<LayoutCommand[]>("worktrees", "layoutCommands", folder),
    [folder],
  );
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [answer, setAnswer] = React.useState<LayoutCommand[] | null>(null);
  const [busy, setBusy] = React.useState(false);
  const denied = useManagedPolicy("limits.worktreeLayoutCommands");
  const may = usePairedMay("POST /local/engine/v1/worktrees/approveLayoutCommand");
  React.useEffect(() => setAnswer(data), [data]);
  if (!shown) return null;
  if (failed && !answer)
    return <EngineLoadFailed busy={refreshing} onRetry={() => void reload()} />;
  const approve = async ({ kind, command, approved }: LayoutCommand) => {
    setBusy(true);
    try {
      // The exact text goes along, so a command that changed meanwhile gets no approval.
      setAnswer(
        await engineCall<LayoutCommand[]>("worktrees", "approveLayoutCommand", {
          folder,
          kind,
          command: approved ? null : command,
        }),
      );
    } catch {
      toast.error(msg("settings.worktrees.save_failed"));
      void reload();
    } finally {
      setBusy(false);
    }
  };
  return answer?.map((item) => (
    <SettingsRow
      key={item.kind}
      icon={Terminal}
      label={msg(
        item.kind === "create"
          ? "settings.worktrees.layout.create"
          : "settings.worktrees.layout.remove",
      )}
      description={
        <>
          {denied ? (
            <ManagedNote
              policy={denied}
              text={msg("managed_policy.worktree_commands", { organization: denied.organization })}
            />
          ) : (
            msg("settings.worktrees.layout.description")
          )}
          <code
            dir="ltr"
            className="mt-2 block max-h-40 overflow-auto border border-border/60 bg-muted/40 p-2 text-start font-mono text-xs whitespace-pre-wrap text-foreground"
          >
            {item.command}
          </code>
        </>
      }
    >
      <span className="flex shrink-0 items-center gap-2">
        <Badge variant={item.approved && !denied ? "secondary" : "outline"}>
          {msg(
            denied
              ? "managed_policy.worktree_commands_off"
              : item.approved
                ? "settings.worktrees.layout.approved"
                : "settings.worktrees.layout.not_approved",
          )}
        </Badge>
        <Button
          size="sm"
          variant="outline"
          disabled={busy || !may || (denied !== null && !item.approved)}
          onClick={() => void approve(item)}
        >
          {msg(
            item.approved ? "settings.worktrees.layout.revoke" : "settings.worktrees.layout.approve",
          )}
        </Button>
      </span>
    </SettingsRow>
  ));
}
