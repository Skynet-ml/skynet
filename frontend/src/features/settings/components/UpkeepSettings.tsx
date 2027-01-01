"use client";

import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import * as React from "react";
import { toast } from "react-toastify";

import { BackgroundService } from "@/features/background-service";
import { KeepAwakeRow } from "@/features/keep-awake";
import { ManagedRow } from "@/features/managed-policy";
import {
  getStorageSizes,
  getUpkeepSwitch,
  putUpkeepSwitch,
  runStorageCleanup,
  type StorageCleanupReport,
  type StorageSizes,
  type UpkeepSwitch,
} from "@/shared/lib/api";
import { formatBytes } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  ArrowClockwise,
  Database,
  FolderOpen,
  GitBranch,
  HardDrive,
  Trash,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";

import { BackgroundActivityRows } from "./BackgroundActivityRows";
import { EngineCleanupRows } from "./EngineCleanupRows";
import { LocalEngineRow } from "./LocalEngineRow";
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

/** The space that each part uses. A part that does not say its size has no row. */
function StorageSizeRows({ sizes }: { sizes: StorageSizes }) {
  const free = sizes.engine_database_free;
  const rows = [
    {
      key: "worktrees",
      icon: GitBranch,
      label: msg("settings.upkeep.size.worktrees"),
      description: msg("settings.upkeep.size.worktrees.description"),
      bytes: sizes.worktrees,
    },
    {
      key: "engine_database",
      icon: Database,
      label: msg("settings.upkeep.size.engine_database"),
      description: free
        ? formatMsg("settings.upkeep.size.engine_database.free", { size: formatBytes(free) })
        : msg("settings.upkeep.size.engine_database.description"),
      bytes: sizes.engine_database,
    },
    {
      key: "engine_files",
      icon: FolderOpen,
      label: msg("settings.upkeep.size.engine_files"),
      description: msg("settings.upkeep.size.engine_files.description"),
      bytes: sizes.engine_files,
    },
    {
      key: "app_database",
      icon: Database,
      label: msg("settings.upkeep.size.app_database"),
      description: msg("settings.upkeep.size.app_database.description"),
      bytes: sizes.app_database,
    },
    {
      key: "app_files",
      icon: FolderOpen,
      label: msg("settings.upkeep.size.app_files"),
      description: msg("settings.upkeep.size.app_files.description"),
      bytes: sizes.app_files,
    },
  ];
  return rows.map(
    ({ key, icon, label, description, bytes }) =>
      bytes !== null && (
        <SettingsRow key={key} icon={icon} label={label} description={description} inline>
          <span className="shrink-0 text-sm tabular-nums text-muted-foreground">
            {formatBytes(bytes)}
          </span>
        </SettingsRow>
      ),
  );
}

/** The upkeep of this computer. A paired browser changes only the cleanup of the engine. */
export function UpkeepSettings() {
  if (!usePairedBrowser()) return <OwnerUpkeep />;
  return (
    <section aria-labelledby="settings-upkeep" className="border-t border-border/40 pt-4">
      <SettingsHeading icon={HardDrive} id="settings-upkeep">
        {msg("settings.upkeep.title")}
      </SettingsHeading>
      <EngineCleanupRows />
    </section>
  );
}

/** What the desktop app does by itself: continue the cut turns, and remove what deleted chats left. */
function OwnerUpkeep() {
  const [restart, setRestart] = useUpkeepSwitch("chat-restart");
  const [cleanup, setCleanup] = useUpkeepSwitch("storage-cleanup");
  const [awake, setAwake] = useUpkeepSwitch("keep-awake");
  const [asking, setAsking] = React.useState(false);
  const [running, setRunning] = React.useState(false);
  const [report, setReport] = React.useState<StorageCleanupReport | null>(null);
  const [sizes, setSizes] = React.useState<StorageSizes | null>(null);
  // A cleanup changes the sizes, so its report reads them again.
  React.useEffect(() => {
    let gone = false;
    getStorageSizes()
      .then((read) => !gone && setSizes(read))
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, [report]);
  // A switch that cannot be read hides only its own row.
  if (restart === null && cleanup === null && awake === null) return null;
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
      {restart !== null && (
        <PrefSwitch
          icon={ArrowClockwise}
          label={msg("settings.upkeep.restart")}
          description={msg("settings.upkeep.restart.description")}
          checked={restart}
          onChange={setRestart}
        />
      )}
      {awake !== null && (
        <ManagedRow paths={["keepAwakeWhileAgentsWork"]}>
          <KeepAwakeRow on={awake} onChange={setAwake} />
        </ManagedRow>
      )}
      <BackgroundService />
      <LocalEngineRow />
      <BackgroundActivityRows />
      {cleanup !== null && (
        <PrefSwitch
          icon={Trash}
          label={msg("settings.upkeep.cleanup")}
          description={msg("settings.upkeep.cleanup.description")}
          checked={cleanup}
          onChange={setCleanup}
        />
      )}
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
      <EngineCleanupRows />
      {sizes && <StorageSizeRows sizes={sizes} />}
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
