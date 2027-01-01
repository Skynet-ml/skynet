"use client";

/*
 * The parts of a schedule's panel: its state with the on/off switch, a row of
 * settings, the times with their editor, Run now and Delete. A scheduled optimization
 * and a scheduled chat are built from them; each passes its own words.
 */

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { scheduleProblem } from "@/shared/lib/schedule-rule";
import { cn } from "@/shared/lib/utils";
import type { ScheduleRule } from "@/shared/types/continuous";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  CalendarBlank,
  Check,
  Info,
  PencilSimple,
  Play,
  Repeat,
  Trash,
  X,
  type Icon,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Bone, IconBone, IconButtonBone, Skeleton, TextBone } from "@/shared/ui/skeleton";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";

import { ScheduleEditor, type ScheduleWords } from "./schedule-editor";

/** A dot and the state in a word: green while the schedule is on. */
export function StatusLabel({
  tone,
  children,
}: {
  tone: "success" | "muted";
  children: React.ReactNode;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 text-sm font-medium",
        tone === "success" ? "text-[var(--success)]" : "text-muted-foreground",
      )}
    >
      <span
        aria-hidden
        className={cn(
          "size-1.5",
          tone === "success" ? "bg-[var(--success)]" : "bg-muted-foreground",
        )}
      />
      {children}
    </span>
  );
}

/** The state of a schedule, a hint such as its next run, and the control that turns it on or off. */
export function ScheduleState({
  tone,
  label,
  hint,
  children,
}: {
  tone: "success" | "muted";
  label: string;
  hint?: string | null;
  /** The switch, or what takes its place. */
  children?: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-4">
      <div className="flex min-w-0 items-center gap-1.5">
        <StatusLabel tone={tone}>{label}</StatusLabel>
        {hint && (
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                className="group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 inline-flex size-6 items-center justify-center rounded-soft text-muted-foreground press duration-150 ease-out hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring motion-reduce:transition-none"
                aria-label={hint}
              >
                <Info className="size-4" aria-hidden="true" />
              </button>
            </TooltipTrigger>
            <TooltipContent className="max-w-none whitespace-nowrap">{hint}</TooltipContent>
          </Tooltip>
        )}
      </div>
      {children}
    </div>
  );
}

/** The bone of a borderless button with an icon and a label, in the button's box. */
export function ActionBone({ label, size = "sm" }: { label: string; size?: "xs" | "sm" }) {
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center font-medium whitespace-nowrap any-pointer-coarse:min-h-[44px]",
        size === "xs" ? "h-7 gap-1 px-2 text-xs" : "h-8 gap-1.5 px-2.5 text-sm",
      )}
    >
      <IconBone className={size === "xs" ? "size-3" : undefined} />
      <TextBone>{label}</TextBone>
    </span>
  );
}

/** The bone of `ScheduleState` with its switch. */
export function ScheduleStateBone({ label, runNow }: { label: string; runNow: boolean }) {
  return (
    <div className="flex items-center justify-between gap-4">
      <div className="flex min-w-0 items-center gap-1.5">
        <span className="inline-flex items-center gap-1.5 text-sm font-medium">
          <Bone className="size-1.5 rounded-none" />
          <TextBone>{label}</TextBone>
        </span>
        <span className="flex size-6 items-center justify-center any-pointer-coarse:size-[44px]">
          <IconBone />
        </span>
      </div>
      <span className="flex shrink-0 items-center gap-2">
        {runNow && <IconButtonBone />}
        <Bone className="h-5 w-9 rounded-full" />
      </span>
    </div>
  );
}

/** The bone of a `SettingRow` that shows one line and an icon action. It belongs in a `dl`. */
export function SettingRowBone({ label, compact }: { label: string; compact?: boolean }) {
  return (
    <SettingRow
      icon={IconBone}
      label={<TextBone>{label}</TextBone>}
      compact={compact}
      action={<IconButtonBone />}
    >
      <p className="text-sm font-medium">
        <Skeleton width="11rem" />
      </p>
    </SettingRow>
  );
}

/** Schedules that did not load, with a way to read them again. */
export function ScheduleLoadError({ text, onRetry }: { text: string; onRetry: () => void }) {
  return (
    <div role="alert">
      <EmptyState
        icon={Repeat}
        title={text}
        action={{ label: msg("settings.retry"), onClick: onRetry }}
      />
    </div>
  );
}

/** Why the schedule is off or waits, under its state. */
export function ScheduleNote({ children }: { children: React.ReactNode }) {
  return (
    <p className="max-w-prose text-sm text-muted-foreground animate-in fade-in-0 slide-in-from-top-1 duration-200 motion-reduce:animate-none">
      {children}
    </p>
  );
}

/** One setting: its icon and name, its value, and an action. It belongs in a `dl`. */
export function SettingRow({
  icon: RowIcon,
  label,
  action,
  compact = false,
  children,
}: {
  icon: Icon | typeof IconBone;
  label: React.ReactNode;
  action?: React.ReactNode;
  /** For a narrow place such as a chat: the value goes under the name on every screen. */
  compact?: boolean;
  children: React.ReactNode;
}) {
  return (
    <div
      className={
        compact
          ? "grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-1 py-2"
          : "grid gap-x-8 gap-y-2 px-5 py-4 sm:px-6 lg:grid-cols-[13rem_minmax(0,1fr)_auto]"
      }
    >
      <dt className="space-y-0.5">
        <span className="flex items-center gap-2 text-sm text-muted-foreground">
          <RowIcon className="size-4 shrink-0" aria-hidden />
          {label}
        </span>
      </dt>
      <dd className={cn("min-w-0", compact && "order-last col-span-2")}>{children}</dd>
      {action && <div className={cn("-my-1", !compact && "lg:justify-self-end")}>{action}</div>}
    </div>
  );
}

/** The pencil that opens a setting. */
function EditButton({
  label,
  disabled,
  onClick,
}: {
  label: string;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          disabled={disabled}
          onClick={onClick}
          aria-label={label}
        >
          <PencilSimple className="size-4" aria-hidden />
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

/** Cancel and Save under an open setting. They match the editor's width, so they split it evenly. */
function SaveRow({
  saveLabel,
  disabled,
  invalid = false,
  onCancel,
  onSave,
}: {
  saveLabel: string;
  disabled: boolean;
  invalid?: boolean;
  onCancel: () => void;
  onSave: () => void;
}) {
  return (
    <div className="grid w-full max-w-xl grid-cols-2 gap-2">
      <Button
        variant="ghost"
        size="icon-sm"
        className="w-full text-muted-foreground hover:text-foreground"
        aria-label={msg("continuous_tab.schedule.cancel")}
        disabled={disabled}
        onClick={onCancel}
      >
        <X className="size-4" aria-hidden />
      </Button>
      <Button
        size="icon-sm"
        className="w-full"
        aria-label={saveLabel}
        disabled={disabled || invalid}
        onClick={onSave}
      >
        <Check className="size-4" aria-hidden />
      </Button>
    </div>
  );
}

/** When the schedule runs, in words; the pencil opens the editor in place. */
export function ScheduleTimes({
  words,
  text,
  rule,
  keeps,
  busy,
  onSave,
  idPrefix,
  compact = false,
}: {
  words: ScheduleWords;
  text: string;
  /** What the editor starts from; null when the times cannot change. */
  rule: ScheduleRule | null;
  /** The present times in words, when `rule` is only a start and cannot show them. */
  keeps?: string;
  busy: boolean;
  /** Save a changed rule and call `close` once it is saved. */
  onSave: (rule: ScheduleRule, close: () => void) => void;
  idPrefix: string;
  compact?: boolean;
}) {
  const [start, setStart] = React.useState<ScheduleRule | null>(null);
  const [editing, setEditing] = React.useState<ScheduleRule | null>(null);
  const kept = keeps != null && editing === start;
  // Save must never replace times that the user did not touch.
  const unchanged = keeps != null ? kept : JSON.stringify(editing) === JSON.stringify(start);
  const close = () => setEditing(null);
  return (
    <SettingRow
      icon={CalendarBlank}
      label={words.label}
      compact={compact}
      action={
        rule &&
        editing === null && (
          <EditButton
            label={msg("continuous_tab.schedule.edit")}
            disabled={busy}
            onClick={() => {
              setStart(rule);
              setEditing(rule);
            }}
          />
        )
      }
    >
      {editing === null ? (
        <p className="text-sm font-medium">{text}</p>
      ) : (
        <div className="space-y-4 animate-in fade-in-0 duration-200 motion-reduce:animate-none">
          <ScheduleEditor
            value={editing}
            onChange={setEditing}
            idPrefix={idPrefix}
            words={words}
            compact={compact}
            keeps={kept ? keeps : undefined}
          />
          <SaveRow
            saveLabel={msg("continuous_tab.schedule.save")}
            disabled={busy}
            invalid={scheduleProblem(editing) != null}
            onCancel={close}
            onSave={() => (unchanged ? close() : onSave(editing, close))}
          />
        </div>
      )}
    </SettingRow>
  );
}

/** Starts one run now; the state and the times of the schedule stay. */
export function RunNowButton({ disabled, onRun }: { disabled: boolean; onRun: () => void }) {
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      className="text-muted-foreground hover:text-foreground"
      disabled={disabled}
      onClick={onRun}
      aria-label={msg("continuous_tab.run_now")}
    >
      <Play
        className="size-4 group-hover/btn:translate-x-0.5 rtl:-scale-x-100 rtl:group-hover/btn:-translate-x-0.5"
        aria-hidden
      />
    </Button>
  );
}

/** Deletes the schedule after a second click, so one stray click keeps it. */
export function DeleteButton({
  busy,
  note,
  onDelete,
  iconOnly = false,
  onAsk,
  label = msg("continuous_tab.delete"),
  confirmLabel = msg("continuous_tab.delete.confirm"),
}: {
  busy: boolean;
  /** What goes away with the schedule and what stays, said before the second click. */
  note: string;
  onDelete: () => void;
  /** For a one-line row: the first button shows only its icon. */
  iconOnly?: boolean;
  /** Tells the row when the question opens and closes, so the row can make room for it. */
  onAsk?: (asking: boolean) => void;
  /** The words of the two clicks, when they do not delete one schedule. */
  label?: string;
  confirmLabel?: string;
}) {
  const [confirming, setConfirming] = React.useState(false);
  const show = (asking: boolean) => {
    setConfirming(asking);
    onAsk?.(asking);
  };
  if (!confirming) {
    const ask = () => show(true);
    return iconOnly ? (
      <Button variant="ghost" size="icon-xs" disabled={busy} aria-label={label} onClick={ask}>
        <Trash aria-hidden />
      </Button>
    ) : (
      <Button variant="ghost" size="sm" disabled={busy} onClick={ask}>
        <Trash className="size-4" aria-hidden />
        {label}
      </Button>
    );
  }
  const size = iconOnly ? "xs" : "sm";
  return (
    <div className={cn("flex items-center gap-2", iconOnly ? "w-full" : "flex-wrap")}>
      <p className={cn("text-muted-foreground", iconOnly ? "min-w-36 flex-1 text-xs" : "text-sm")}>
        {note}
      </p>
      <Button
        variant="destructive"
        size={size}
        // On a phone a long label takes two lines, so the note keeps to three and the row does not grow.
        className={iconOnly ? "shrink whitespace-normal" : undefined}
        disabled={busy}
        onClick={onDelete}
      >
        <Trash className={iconOnly ? undefined : "size-4"} aria-hidden />
        {confirmLabel}
      </Button>
      <Button variant="ghost" size={size} disabled={busy} onClick={() => show(false)}>
        {msg("continuous_tab.schedule.cancel")}
      </Button>
    </div>
  );
}
