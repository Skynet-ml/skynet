"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { StorageApi } from "@/features/local-engine/types";
import { formatBytes } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Database } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

type EngineDatabase = Awaited<ReturnType<StorageApi["database"]>>;
const readDatabase = () => engineCall<EngineDatabase>("storage", "database");

/** Give the empty space of the engine's database back. Shows only while the engine offers it. */
export function DatabaseRow() {
  const { data, reload } = useEngineRead(readDatabase);
  const [asking, setAsking] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const may = usePairedMay("POST /local/engine/v1/storage/shrinkDatabase");
  if (!data?.shrink) return null;
  const { freeBytes, shrink } = data;
  const run = async () => {
    setBusy(true);
    try {
      await engineCall("storage", "shrinkDatabase");
      void reload();
    } catch {
      toast.error(msg("settings.upkeep.run_failed"));
    } finally {
      setBusy(false);
      setAsking(false);
    }
  };
  return (
    <>
      <SettingsRow
        icon={Database}
        label={msg("settings.database.shrink")}
        description={
          <>
            {msg("settings.database.shrink.description", { size: formatBytes(freeBytes) })}
            {shrink.failed && <> {msg("settings.database.shrink.failed")}</>}
          </>
        }
      >
        <Button size="sm" variant="outline" disabled={!may} onClick={() => setAsking(true)}>
          {msg("settings.database.shrink.button")}
        </Button>
      </SettingsRow>
      <ConfirmDialog
        open={asking}
        onOpenChange={(open) => !busy && setAsking(open)}
        title={msg("settings.database.shrink.ask")}
        description={msg("settings.database.shrink.warning", { count: shrink.minutes })}
        confirmLabel={msg("settings.database.shrink.button")}
        cancelLabel={msg("project_actions.cancel")}
        variant="danger"
        pending={busy}
        pendingName="engine-database"
        onConfirm={() => void run()}
      />
    </>
  );
}
