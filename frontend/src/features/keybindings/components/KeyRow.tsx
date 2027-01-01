"use client";

import * as React from "react";

import type { KeyBinding, KeyCondition } from "@/features/local-engine/types";
import { useIsMac } from "@/shared/hooks/use-is-mac";
import { keyLabels, pauseKeys, type KeyCommand } from "@/shared/lib/key-rules";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ArrowCounterClockwise, Plus, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { hasOwnDefault } from "../lib/bindings";
import { commandName } from "../lib/command-names";
import { recordedKeys } from "../lib/recorded-keys";
import { ConditionButton } from "./ConditionButton";

function RowButton({
  label,
  disabled,
  onClick,
  children,
}: {
  label: string;
  disabled: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        size="icon-sm"
        variant="ghost"
        aria-label={label}
        disabled={disabled}
        onClick={onClick}
      >
        {children}
      </Button>
    </TooltipButton>
  );
}

/** One shortcut of a command. `row` is null for a command that never had keys. */
export function KeyRow({
  command,
  row,
  busy,
  takenBy,
  takenUnder,
  onRecord,
  onWhen,
  onClear,
  onReset,
}: {
  command: KeyCommand;
  row: KeyBinding | null;
  busy: boolean;
  /** The command that already uses these keys in the same place, or null. */
  takenBy: (key: string, adds: boolean) => KeyCommand | null;
  /** The command that would share this row's keys under another condition, or null. */
  takenUnder: (condition: KeyCondition | undefined) => KeyCommand | null;
  onRecord: (key: string, adds: boolean) => void;
  onWhen: (when: string) => void;
  onClear: () => void;
  onReset: () => void;
}) {
  const mac = useIsMac();
  const [recording, setRecording] = React.useState<"change" | "add" | null>(null);
  const [problem, setProblem] = React.useState<string | null>(null);
  const field = React.useRef<HTMLButtonElement>(null);
  const name = commandName(command);
  const keys = row && row.when !== "false" ? row.key : null;

  const hint = problem ?? (recording ? msg("keybindings.recording") : "");

  const start = (kind: "change" | "add") => {
    setProblem(null);
    setRecording(kind);
    field.current?.focus();
  };

  const press = React.useEffectEvent((event: KeyboardEvent) => {
    const bare = !event.metaKey && !event.ctrlKey && !event.altKey;
    // Tab leaves the row, so the keyboard is never stuck here.
    if (bare && event.key === "Tab") return setRecording(null);
    event.preventDefault();
    event.stopImmediatePropagation();
    if (bare && !event.shiftKey && event.key === "Escape") return setRecording(null);
    const next = recordedKeys(event);
    if (next === null) return;
    if (next === false) return setProblem(msg("keybindings.refused"));
    const adds = recording === "add";
    const owner = takenBy(next, adds);
    if (owner)
      return setProblem(formatMsg("snap_shot.shortcut_conflict", { name: commandName(owner) }));
    setProblem(null);
    setRecording(null);
    if (adds || next !== keys) onRecord(next, adds);
  });
  React.useEffect(() => {
    if (!recording) return;
    const listener = (event: KeyboardEvent) => press(event);
    pauseKeys(true);
    // Capture: the Settings dialog also closes with Esc.
    window.addEventListener("keydown", listener, true);
    return () => {
      pauseKeys(false);
      window.removeEventListener("keydown", listener, true);
    };
  }, [recording]);

  return (
    <SettingsRow label={name} description={hint || undefined}>
      <div className="flex items-center gap-1">
        <span className="sr-only" aria-live="polite">
          {hint}
        </span>
        <Button
          ref={field}
          type="button"
          variant="outline"
          size="sm"
          className={TOUCH_FIELD_SM}
          disabled={busy}
          aria-label={formatMsg("keybindings.change", {
            name,
            keys: keys ? keyLabels(keys, mac).join(" ") : msg("keybindings.none"),
          })}
          aria-pressed={recording !== null}
          onClick={() => start("change")}
          onBlur={() => {
            setProblem(null);
            setRecording(null);
          }}
        >
          {recording ? (
            msg("snap_shot.shortcut_press")
          ) : keys ? (
            <span dir="ltr">{keyLabels(keys, mac).join(" ")}</span>
          ) : (
            <span className="text-muted-foreground">{msg("keybindings.none")}</span>
          )}
        </Button>
        {row && keys && (
          <>
            <RowButton
              label={formatMsg("keybindings.add", { name })}
              disabled={busy}
              onClick={() => start("add")}
            >
              <Plus className="size-3.5" aria-hidden="true" />
            </RowButton>
            <ConditionButton
              name={name}
              keys={keys}
              when={row.when}
              busy={busy}
              takenBy={takenUnder}
              onSave={onWhen}
            />
            <RowButton
              label={formatMsg("keybindings.clear", { name })}
              disabled={busy}
              onClick={onClear}
            >
              <X className="size-3.5" aria-hidden="true" />
            </RowButton>
          </>
        )}
        {row?.custom && (row.original || hasOwnDefault(command)) && (
          <RowButton
            label={formatMsg("keybindings.reset", { name })}
            disabled={busy}
            onClick={onReset}
          >
            <ArrowCounterClockwise className="size-3.5" aria-hidden="true" />
          </RowButton>
        )}
      </div>
    </SettingsRow>
  );
}
