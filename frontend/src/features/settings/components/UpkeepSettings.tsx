"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  getUpkeepSwitch,
  putUpkeepSwitch,
  runStorageCleanup,
  type StorageCleanupReport,
  type UpkeepSwitch,
} from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ArrowClockwise, HardDrive, Trash } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";

import { PrefSwitch } from "./PrefRows";

/** One switch of the backend; null until it is read. A failed save puts the old value back. */
function useUpkeepSwitch(name: UpkeepSwitch): [boolean | null, (on: boolean) => void] {
  const [on, setOn] = React.useState<boolean | null>(null);
  React.useEffect(() => {
    let gone = false;
    getUpkeepSwitch(name)
      .then((read) => !gone && setOn(read.enabled))
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, [name]);
  const change = (next: boolean) => {
    setOn(next);
    putUpkeepSwitch(name, next).catch(() => {
      setOn(!next);
      toast.error(msg("settings.upkeep.save_failed"));
    });
  };
  return [on, change];
}

/** Say why a worktree stays. */
function keptText(reason: string): string {
  switch (reason) {
    case "dirty":
      return msg("settings.upkeep.kept.dirty");
    case "in_use":
      return msg("settings.upkeep.kept.in_use");
    case "no_branch":
      return msg("settings.upkeep.kept.no_branch");
    case "not_managed":
      return msg("settings.upkeep.kept.not_managed");
    default:
      return msg("settings.upkeep.kept.failed");
  }
}

/** What the desktop app does by itself: continue the cut turns, and remove what deleted chats left. */
export function UpkeepSettings() {
  const [restart, setRestart] = useUpkeepSwitch("chat-restart");
  const [cleanup, setCleanup] = useUpkeepSwitch("storage-cleanup");
  const [asking, setAsking] = React.useState(false);
  const [running, setRunning] = React.useState(false);
  const [report, setReport] = React.useState<StorageCleanupReport | null>(null);
  if (restart === null || cleanup === null) return null;
  const run = () => {
    setRunning(true);
    runStorageCleanup()
      .then(setReport)
      .catch(() => toast.error(msg("settings.upkeep.run_failed")))
      .finally(() => {
        setRunning(false);
        setAsking(false);
      });
  };
  return (
    <section aria-labelledby="settings-upkeep" className="border-t border-border/40 pt-4">
      <SettingsHeading icon={HardDrive} id="settings-upkeep">
        {msg("settings.upkeep.title")}
      </SettingsHeading>
      <PrefSwitch
        icon={ArrowClockwise}
        label={msg("settings.upkeep.restart")}
        description={msg("settings.upkeep.restart.description")}
        checked={restart}
        onChange={setRestart}
      />
      <PrefSwitch
        icon={Trash}
        label={msg("settings.upkeep.cleanup")}
        description={msg("settings.upkeep.cleanup.description")}
        checked={cleanup}
        onChange={setCleanup}
      />
      <SettingsRow
        icon={Trash}
        label={msg("settings.upkeep.run")}
        description={msg("settings.upkeep.run.description")}
      >
        <Button size="sm" variant="outline" onClick={() => setAsking(true)}>
          {msg("settings.upkeep.run.button")}
        </Button>
      </SettingsRow>
      {report && (
        <div role="status" className="flex flex-col gap-1 pb-2 text-xs text-muted-foreground">
          <p>{formatMsg("settings.upkeep.removed", { count: report.worktrees.length })}</p>
          {report.kept.map(({ path, reason }) => (
            <p key={path}>
              <bdi dir="ltr" className="break-all">
                {path}
              </bdi>
              {": "}
              {keptText(reason)}
            </p>
          ))}
        </div>
      )}
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={msg("settings.upkeep.run")}
        description={msg("settings.upkeep.run.confirm")}
        confirmLabel={msg("settings.upkeep.run.button")}
        cancelLabel={msg("settings.security.macs.cancel")}
        onConfirm={run}
        variant="danger"
        pending={running}
        pendingName="storage-cleanup"
      />
    </section>
  );
}
