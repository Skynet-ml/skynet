"use client";

import * as React from "react";

import type { CleanupRules, WorktreeCleanupRules } from "@/features/local-engine/types";
import { ManagedRow } from "@/features/managed-policy";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  CheckCircle,
  ClockCounterClockwise,
  File,
  GitBranch,
  GitMerge,
  Trash,
  type Icon,
} from "@/shared/ui/icons";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";

const DAYS = [3, 7, 14, 30, 90];
const SETTLED_DAYS = [0, 3, 7, 14, 30];
const KEEP = ["any-local-files", "uncommitted-changes", "tracked-changes"] as const;

type SwitchRule = "worktreeOnDelete" | "worktreeOnMerge" | "worktreeUnchanged";
type DaysRule = "worktreeAfterDays" | "worktreeSettledAfterDays";

export const cleansWorktrees = (rules: WorktreeCleanupRules) =>
  rules.worktreeAfterDays !== null ||
  rules.worktreeSettledAfterDays !== null ||
  rules.worktreeOnMerge ||
  rules.worktreeOnDelete ||
  rules.worktreeUnchanged;

/** The name of each choice of files that keep a worktree, and what it deletes. */
export const keepTexts = (): Record<CleanupRules["keepWhen"], [string, string]> => ({
  "any-local-files": [msg("settings.cleanup.keep.any"), msg("settings.cleanup.keep.any.description")],
  "uncommitted-changes": [
    msg("settings.cleanup.keep.uncommitted"),
    msg("settings.cleanup.keep.uncommitted.description"),
  ],
  "tracked-changes": [msg("settings.cleanup.keep.tracked"), msg("settings.cleanup.keep.tracked.description")],
});

/** One rule that deletes after some days. `days` is undefined while the rules load, and null while the rule is off. */
export function CleanupDaysRow({
  icon,
  label,
  description,
  days,
  choices = DAYS,
  onChange,
}: {
  icon: Icon;
  label: string;
  description?: string;
  days: number | null | undefined;
  choices?: readonly number[];
  onChange: (days: number | null) => void;
}) {
  const all = days == null ? choices : [...new Set([...choices, days])].sort((a, b) => a - b);
  return (
    <PrefSelect
      icon={icon}
      label={label}
      description={description}
      value={days === undefined ? null : String(days ?? "off")}
      options={[
        { value: "off", label: msg("settings.cleanup.off") },
        ...all.map((count) => ({
          value: String(count),
          label: count === 0 ? msg("settings.cleanup.at_once") : msg("settings.cleanup.after_days", { count }),
        })),
      ]}
      onChange={(picked) => onChange(picked === "off" ? null : Number(picked))}
    />
  );
}

/** Asks before a change that can delete worktrees. */
export function CleanupRuleDialog({
  open,
  keepWhen,
  onCancel,
  onConfirm,
}: {
  open: boolean;
  /** The files that keep a worktree after the change, when they are known. */
  keepWhen?: CleanupRules["keepWhen"];
  onCancel: () => void;
  onConfirm: () => void;
}) {
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={(next) => !next && onCancel()}
      title={msg("settings.cleanup.rule.ask")}
      description={
        <>
          {msg("settings.cleanup.rule.warning")} {keepWhen && keepTexts()[keepWhen][1]}
        </>
      }
      confirmLabel={msg("settings.cleanup.rule.confirm")}
      cancelLabel={msg("project_actions.cancel")}
      variant="danger"
      onConfirm={onConfirm}
    />
  );
}

/**
 * The rules that delete worktrees, in general or in one project. The engine cleans at once after a
 * change, so each change that can delete asks first.
 */
export function WorktreeCleanupRows({
  rules,
  inProject = false,
  onSave,
}: {
  /** Null while the rules load. */
  rules: WorktreeCleanupRules | null;
  /** The rows are in the `RuleRow` of a project, which shows the organization's policy itself. */
  inProject?: boolean;
  onSave: (patch: Partial<WorktreeCleanupRules>) => void;
}) {
  const [asking, setAsking] = React.useState<Partial<WorktreeCleanupRules> | null>(null);
  const pick = (patch: Partial<WorktreeCleanupRules>) => {
    const [value] = Object.values(patch);
    // A change that only turns a rule off deletes nothing.
    const safe = value === null || value === false || value === "any-local-files";
    if (safe || ("keepWhen" in patch && !cleansWorktrees(rules!))) onSave(patch);
    else setAsking(patch);
  };
  const managed = (name: string, row: React.ReactNode) =>
    inProject ? row : <ManagedRow paths={["worktreeCleanup", `storageCleanup.${name}`]}>{row}</ManagedRow>;
  const switchRow = (name: SwitchRule, icon: Icon, label: string, description: string) =>
    managed(
      name,
      <PrefSwitch
        icon={icon}
        label={label}
        description={description}
        checked={rules && rules[name]}
        onChange={(on) => pick({ [name]: on })}
      />,
    );
  const daysRow = (name: DaysRule, icon: Icon, label: string, description: string, choices?: readonly number[]) =>
    managed(
      name,
      <CleanupDaysRow
        icon={icon}
        label={label}
        description={description}
        days={rules?.[name]}
        choices={choices}
        onChange={(days) => pick({ [name]: days })}
      />,
    );
  const keep = keepTexts();
  return (
    <>
      {switchRow(
        "worktreeOnDelete",
        Trash,
        msg("settings.cleanup.on_delete"),
        msg("settings.cleanup.on_delete.description"),
      )}
      {switchRow(
        "worktreeOnMerge",
        GitMerge,
        msg("settings.cleanup.on_merge"),
        msg("settings.cleanup.on_merge.description"),
      )}
      {daysRow(
        "worktreeAfterDays",
        ClockCounterClockwise,
        msg("settings.cleanup.inactive"),
        msg("settings.cleanup.inactive.description"),
      )}
      {daysRow(
        "worktreeSettledAfterDays",
        CheckCircle,
        msg("settings.cleanup.settled"),
        msg("settings.cleanup.settled.description"),
        SETTLED_DAYS,
      )}
      {switchRow(
        "worktreeUnchanged",
        GitBranch,
        msg("settings.cleanup.unchanged"),
        msg("settings.cleanup.unchanged.description"),
      )}
      {managed(
        "worktreeKeepWhen",
        <PrefSelect<CleanupRules["keepWhen"]>
          icon={File}
          label={msg("settings.cleanup.keep")}
          description={rules ? keep[rules.keepWhen][1] : undefined}
          value={rules && rules.keepWhen}
          options={KEEP.map((value) => ({ value, label: keep[value][0] }))}
          onChange={(keepWhen) => pick({ keepWhen })}
        />,
      )}
      <CleanupRuleDialog
        open={asking !== null}
        keepWhen={asking?.keepWhen ?? rules?.keepWhen}
        onCancel={() => setAsking(null)}
        onConfirm={() => {
          onSave(asking!);
          setAsking(null);
        }}
      />
    </>
  );
}
