"use client";

import { useEffect, useId, useState, useSyncExternalStore } from "react";
// The bare package, as in LocalCliUsagePanel: the stylesheet import breaks the node tests.
import Skeleton from "react-loading-skeleton";

import { fetchWithAuthRetry } from "@/shared/lib/api";
import { runCliLabel } from "@/shared/lib/cli-providers";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { ArrowsClockwise, DownloadSimple } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Spinner } from "@/shared/ui/spinner";
import { loadUpdates, readUpdates, runUpdate, subscribeUpdates } from "../lib/update-store";
import { canUpdate, CliUpdateNote } from "./CliUpdate";

/** Updates every CLI that has a newer version. Shows only when there are two or more. */
function UpdateAll() {
  const { updates, progress } = useSyncExternalStore(subscribeUpdates, readUpdates, readUpdates);
  // The CLIs of the running "Update all", so the row stays until the last one ends.
  const [batch, setBatch] = useState<readonly string[]>([]);
  const [busy, setBusy] = useState(false);
  useEffect(() => void loadUpdates(), []);

  const ready = updates.filter(canUpdate).map((item) => item.id);
  const failed = batch.filter((id) =>
    ["busy", "unchanged", "timeout", "error"].includes(progress[id]?.status ?? ""),
  );
  if (!busy && ready.length < 2 && failed.length === 0) return null;

  const updateAll = async () => {
    setBatch(ready);
    setBusy(true);
    // One at a time: two package manager updates at once can break each other.
    for (const id of ready) await runUpdate(id);
    setBusy(false);
  };
  const names = new Intl.ListFormat(getActiveIntlLocale()).format(
    (busy ? batch : ready.length ? ready : failed).map(runCliLabel),
  );
  return (
    <div>
      <SettingsRow icon={DownloadSimple} label={msg("localUsage.updateAllTitle")} description={names}>
        {(busy || ready.length > 0) && (
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void updateAll()}>
            {busy && <Spinner now size="sm" />}
            {msg(busy ? "localUsage.updatingAll" : "localUsage.updateAll")}
          </Button>
        )}
      </SettingsRow>
      {failed.map((id) => (
        <CliUpdateNote
          key={id}
          name={runCliLabel(id)}
          update={updates.find((item) => item.id === id)}
          progress={progress[id]}
        />
      ))}
    </div>
  );
}

async function autoUpdate(init: RequestInit): Promise<boolean> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-auto-update`, init);
  if (!res.ok) throw new Error(`CLI auto-update setting failed: ${res.status}`);
  return ((await res.json()) as { enabled: boolean }).enabled === true;
}

/** The one setting of the automatic updates. */
function AutoUpdateSwitch() {
  const id = useId();
  // "none": the setting cannot be read, so there is nothing to change.
  const [enabled, setEnabled] = useState<boolean | "loading" | "none">("loading");
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let gone = false;
    autoUpdate({ method: "GET" }).then(
      (value) => !gone && setEnabled(value),
      () => !gone && setEnabled("none"),
    );
    return () => {
      gone = true;
    };
  }, []);
  if (enabled === "none") return null;

  const change = async (next: boolean) => {
    setFailed(false);
    setSaving(true);
    setEnabled(next);
    try {
      await autoUpdate({
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: next }),
      });
    } catch {
      setEnabled(!next);
      setFailed(true);
    }
    setSaving(false);
  };
  return (
    <div>
      <SettingsRow
        inline
        icon={ArrowsClockwise}
        label={<span id={id}>{msg("localUsage.autoUpdate")}</span>}
        description={<span id={`${id}-hint`}>{msg("localUsage.autoUpdateHint")}</span>}
      >
        {enabled === "loading" ? (
          <Skeleton width={36} height={20} />
        ) : (
          <Switch
            checked={enabled}
            disabled={saving}
            onCheckedChange={(next) => void change(next)}
            aria-labelledby={id}
            aria-describedby={`${id}-hint`}
          />
        )}
      </SettingsRow>
      {failed && <InlineErrorRow message={msg("localUsage.autoUpdateFailed")} />}
    </div>
  );
}

/** "Update all" and the setting of the automatic updates. For local mode only. */
export function CliUpdateControls() {
  return (
    <div>
      <UpdateAll />
      <AutoUpdateSwitch />
    </div>
  );
}
