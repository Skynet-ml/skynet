"use client";

import * as React from "react";
import { engineCall, useEngineRead } from "@/features/local-engine";
import type { AccountInfo } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { PairedFields } from "@/shared/ui/paired-may";

const readCursor = async () =>
  (await engineCall<AccountInfo[]>("providers", "list")).find(
    ({ cursor, signIn }) => cursor && signIn === "signed_in",
  ) ?? null;

/** Cursor tells the use of an account only to its key, so the engine sends the key only after this switch. */
export function CursorUsageSwitch({ onChanged }: { onChanged: () => void }) {
  const { shown, data, reload } = useEngineRead(readCursor);
  const [busy, setBusy] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  if (!shown || !data?.cursor) return null;
  const change = async (allowed: boolean) => {
    setBusy(true);
    setFailed(false);
    try {
      await engineCall("providers", "setUsageAccess", data.account, allowed ? "allowed" : "denied");
      await reload();
      onChanged();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <SettingsRow inline label={msg("wrapped.cursor")} description={msg("wrapped.cursor_help")}>
        <PairedFields call="POST /local/engine/v1/providers/setUsageAccess">
          <Switch
            checked={data.cursor.usageAllowed}
            disabled={busy}
            onCheckedChange={(allowed) => void change(allowed)}
            aria-label={msg("wrapped.cursor")}
          />
        </PairedFields>
      </SettingsRow>
      {failed && <InlineErrorRow message={msg("wrapped.cursor_failed")} />}
    </>
  );
}
