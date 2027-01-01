"use client";

import * as React from "react";

import { useEngineRead } from "@/features/local-engine";
import type { KeyBinding } from "@/features/local-engine/types";
import { KEY_COMMANDS, sameKeys, worksSomewhere, type KeyCommand } from "@/shared/lib/key-rules";
import { msg } from "@/shared/lib/messages";
import { Disclosure } from "@/shared/ui/disclosure";
import { Keyboard } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import {
  addKeys,
  appBindings,
  changeKeys,
  changeWhen,
  clearKeys,
  readBindings,
  resetKeys,
  useBindings,
} from "../lib/bindings";
import { KeyRow } from "./KeyRow";

/** The keys of the app's commands, which the user can change. Hidden while the engine is off. */
export function KeybindingsSection() {
  const { shown, failed, refreshing, reload } = useEngineRead(readBindings);
  const saved = useBindings();
  const [open, setOpen] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const may = usePairedMay("POST /local/engine/v1/keybindings/set");
  const [unsaved, setUnsaved] = React.useState(false);
  if (!shown) return null;

  const bindings = saved && appBindings(saved);
  const run = async (change: Promise<void>) => {
    setBusy(true);
    setUnsaved(false);
    try {
      await change;
    } catch {
      setUnsaved(true);
    } finally {
      setBusy(false);
    }
  };
  const takenBy = (row: KeyBinding | null) => (key: string, adds: boolean) => {
    const condition = row?.when === "false" ? undefined : row?.condition;
    const other = bindings?.find(
      (rule) => (adds || rule !== row) && sameKeys(rule, { key, condition }),
    );
    return (other?.command as KeyCommand | undefined) ?? null;
  };

  return (
    <section aria-labelledby="settings-keybindings" className="border-t border-border/40 pt-4">
      <SettingsHeading icon={Keyboard} id="settings-keybindings">
        {msg("agent.hotkeys.title")}
      </SettingsHeading>
      {!bindings ? (
        failed ? (
          <InlineErrorRow
            className="mt-3"
            message={msg("keybindings.load_failed")}
            action={
              <RetryIconButton
                label={msg("notifications.retry")}
                loading={refreshing}
                onClick={() => void reload()}
              />
            }
          />
        ) : (
          <RowsSkeleton rows={1} />
        )
      ) : (
        <>
          {unsaved && (
            <InlineErrorRow
              className="mt-3"
              message={msg("keybindings.save_failed")}
              onDismiss={() => setUnsaved(false)}
            />
          )}
          {saved.broken && (
            <p className="mt-2 text-xs text-muted-foreground">{msg("keybindings.broken")}</p>
          )}
          <Disclosure
            id="keybindings-rows"
            label={msg("keybindings.all")}
            open={open}
            onOpenChange={setOpen}
          >
            {open &&
              KEY_COMMANDS.flatMap((command) => {
                const rows: Array<KeyBinding | null> = bindings.filter(
                  (rule) =>
                    rule.command === command && (rule.when === "false" || worksSomewhere(rule)),
                );
                return (rows.length > 0 ? rows : [null]).map((row, at) => (
                  <KeyRow
                    key={`${command}:${at}`}
                    command={command}
                    row={row}
                    busy={busy || !may}
                    takenBy={takenBy(row)}
                    onRecord={(key, adds) =>
                      void run(adds && row ? addKeys(command, row, key) : changeKeys(command, row, key))
                    }
                    takenUnder={(condition) =>
                      (bindings.find(
                        (rule) => row && rule !== row && sameKeys(rule, { key: row.key, condition }),
                      )?.command as KeyCommand | undefined) ?? null
                    }
                    onWhen={(when) => row && void run(changeWhen(row, when))}
                    onClear={() => row && void run(clearKeys(row))}
                    onReset={() => row && void run(resetKeys(row))}
                  />
                ));
              })}
          </Disclosure>
        </>
      )}
    </section>
  );
}
