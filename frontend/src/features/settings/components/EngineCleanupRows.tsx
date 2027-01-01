"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { CleanupReport, CleanupRules } from "@/features/local-engine/types";
import { ManagedRow } from "@/features/managed-policy";
import { cleansWorktrees, CleanupDaysRow, keepTexts, WorktreeCleanupRows } from "@/features/text-generation";
import { formatBytes, formatRelativeTime } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  File,
  Globe,
  Trash,
  Wrench,
  type Icon,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { PairedFields } from "@/shared/ui/paired-may";

import { useEngineSetting } from "../hooks/use-engine-setting";
import { DatabaseRow } from "./DatabaseRow";
import { EngineLoadFailed } from "./EngineLoadFailed";
import { PrefSwitch } from "./PrefRows";

const REPORT_MS = 15_000;
type DaysRule = "browserFilesAfterDays" | "logsAfterDays";

const readLast = () => engineCall<CleanupReport | null>("storage", "lastCleanup");

const cleansAnything = (rules: CleanupRules) =>
  cleansWorktrees(rules) || rules.browserFilesAfterDays !== null || rules.logsAfterDays !== null;

/** What one part of a cleanup did, in words. The engine's own reasons are English, so they stay out. */
function entryText({ kind, outcome, path, chatTitle, bytes }: CleanupReport["entries"][number]) {
  const thing =
    kind === "worktree"
      ? msg("settings.cleanup.entry.worktree")
      : kind === "logs"
        ? msg("settings.cleanup.entry.logs")
        : msg("settings.cleanup.entry.browser");
  const result =
    outcome === "removed"
      ? msg("settings.cleanup.outcome.removed")
      : outcome === "kept"
        ? msg("settings.cleanup.outcome.kept")
        : msg("settings.cleanup.outcome.failed");
  const name = chatTitle ?? path?.split("/").findLast(Boolean);
  return (
    <>
      {thing}
      {name && (
        <>
          {" "}
          <bdi>{name}</bdi>
        </>
      )}
      {": "}
      {result}
      {bytes ? ` (${formatBytes(bytes)})` : ""}
    </>
  );
}

function LastCleanup({ report }: { report: CleanupReport }) {
  return (
    <div role="status" className="flex flex-col gap-1 pb-2 text-xs text-muted-foreground">
      <p>
        {msg("settings.cleanup.last", {
          when: formatRelativeTime(report.finishedAt),
          size: formatBytes(report.bytesFreed),
          removed: report.removed,
          kept: report.kept,
          failed: report.failed,
        })}
      </p>
      {report.entries.length > 0 && (
        <ul className="flex max-h-40 flex-col gap-1 overflow-y-auto">
          {report.entries.map((entry, index) => (
            <li key={index} className="break-words">
              {entryText(entry)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/**
 * The engine's clean-up rules, all off at first. The engine cleans at once after a change of the
 * rules, so each change that can delete asks first. Nothing without the engine.
 */
export function EngineCleanupRows() {
  const engine = useEngineSetting<CleanupRules>("storage", "cleanup");
  const { data: read, reload: readAgain } = useEngineRead(readLast, REPORT_MS);
  const [ran, setRan] = React.useState<CleanupReport | null>(null);
  const [asking, setAsking] = React.useState<Partial<CleanupRules> | "run" | null>(null);
  const [busy, setBusy] = React.useState(false);
  React.useEffect(() => setRan(null), [read]);
  const { value: rules, change } = engine;
  if (!engine.shown) return null;
  if (engine.failed)
    return <EngineLoadFailed busy={engine.refreshing} onRetry={() => void engine.reload()} />;

  const save = async (patch: Partial<CleanupRules>) => {
    await change({ ...rules!, ...patch }, () => engineCall("storage", "changeCleanup", patch));
    void readAgain();
  };
  const run = async () => {
    setBusy(true);
    try {
      setRan(await engineCall<CleanupReport>("storage", "runCleanup"));
    } catch {
      toast.error(msg("settings.upkeep.run_failed"));
    } finally {
      setBusy(false);
      setAsking(null);
    }
  };
  /** A change that only turns a rule off deletes nothing. */
  const pick = (patch: Partial<CleanupRules>) => {
    const [value] = Object.values(patch);
    if (value === null || value === false) void save(patch);
    else setAsking(patch);
  };

  const daysRow = (name: DaysRule, path: string, icon: Icon, label: string) => (
    <ManagedRow paths={[`storageCleanup.${path}`]}>
      <CleanupDaysRow icon={icon} label={label} days={rules?.[name]} onChange={(days) => pick({ [name]: days })} />
    </ManagedRow>
  );
  const report = ran ?? read;
  const ready = rules !== null && cleansAnything(rules);
  return (
    <>
      <PairedFields call="POST /local/engine/v1/storage/changeCleanup">
        <WorktreeCleanupRows rules={rules} onSave={(patch) => void save(patch)} />
        {daysRow("browserFilesAfterDays", "browserArtifactsAfterDays", Globe, msg("settings.cleanup.browser"))}
        {daysRow("logsAfterDays", "logsAfterDays", File, msg("settings.cleanup.logs"))}
        <ManagedRow paths={["deleteOldToolCalls"]}>
          <PrefSwitch
            icon={Wrench}
            label={msg("settings.cleanup.old_tool_calls")}
            description={msg("settings.cleanup.old_tool_calls.description")}
            checked={rules && rules.oldToolCalls}
            onChange={(on) => pick({ oldToolCalls: on })}
          />
        </ManagedRow>
        <SettingsRow
          icon={Trash}
          label={msg("settings.cleanup.run")}
          description={
            ready ? msg("settings.cleanup.run.description") : msg("settings.cleanup.run.no_rule")
          }
        >
          <Button size="sm" variant="outline" disabled={!ready} onClick={() => setAsking("run")}>
            {msg("settings.cleanup.run.button")}
          </Button>
        </SettingsRow>
      </PairedFields>
      {report ? (
        <LastCleanup report={report} />
      ) : (
        <p className="pb-2 text-xs text-muted-foreground">{msg("settings.cleanup.never")}</p>
      )}
      <DatabaseRow />
      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(open) => !open && setAsking(null)}
        title={
          asking === "run" ? msg("settings.cleanup.run.ask") : msg("settings.cleanup.rule.ask")
        }
        description={
          asking !== null && asking !== "run" && asking.oldToolCalls ? (
            msg("settings.cleanup.old_tool_calls.warning")
          ) : (
            <>
              {asking === "run"
                ? msg("settings.cleanup.run.warning")
                : msg("settings.cleanup.rule.warning")}{" "}
              {rules && keepTexts()[rules.keepWhen][1]}
            </>
          )
        }
        confirmLabel={
          asking === "run" ? msg("settings.cleanup.run.button") : msg("settings.cleanup.rule.confirm")
        }
        cancelLabel={msg("project_actions.cancel")}
        variant="danger"
        pending={busy}
        pendingName="engine-cleanup"
        onConfirm={() => {
          if (asking === "run") return void run();
          const patch = asking!;
          setAsking(null);
          void save(patch);
        }}
      />
    </>
  );
}
