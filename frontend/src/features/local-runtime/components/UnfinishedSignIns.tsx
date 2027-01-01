"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { engineCall } from "@/features/local-engine";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Button } from "@/shared/ui/primitives/button";
import { announceChange } from "./ProviderSetup";

interface UnfinishedSignIn {
  readonly id: string;
  /** It can hold the email of the account. */
  readonly name: string;
}

/** The sign-ins of an account that stopped halfway. The engine keeps each one until the user removes it. */
export function UnfinishedSignIns({ account }: { account: string }) {
  const [rows, setRows] = React.useState<readonly UnfinishedSignIn[]>([]);
  const [asked, setAsked] = React.useState<UnfinishedSignIn | null>(null);
  const [busy, setBusy] = React.useState(false);
  React.useEffect(() => {
    let current = true;
    engineCall<UnfinishedSignIn[]>("providers", "unfinishedSignIns", account).then(
      (next) => current && setRows(next),
      // Without an answer there is nothing to offer.
      () => {},
    );
    return () => {
      current = false;
    };
  }, [account]);
  const remove = async (row: UnfinishedSignIn) => {
    setBusy(true);
    try {
      await engineCall("providers", "removeSignIn", account, row.id);
      setRows((now) => now.filter(({ id }) => id !== row.id));
      announceChange();
    } catch {
      toast.error(msg("local_providers.remove_sign_in.failed"));
    } finally {
      setBusy(false);
      setAsked(null);
    }
  };
  return (
    <>
      {rows.map((row) => (
        <div key={row.id} className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span className="min-w-0 flex-1 break-words">
            {formatMsg("local_providers.remove_sign_in.row", { name: `⁨${row.name}⁩` })}
          </span>
          <Button type="button" variant="outline" size="sm" onClick={() => setAsked(row)}>
            {msg("local_providers.remove_sign_in.action")}
          </Button>
        </div>
      ))}
      <ConfirmDialog
        open={asked !== null}
        onOpenChange={(open) => !open && setAsked(null)}
        variant="danger"
        title={msg("local_providers.remove_sign_in.title")}
        description={msg("local_providers.remove_sign_in.help")}
        confirmLabel={msg("local_providers.remove_sign_in.action")}
        cancelLabel={msg("shared.agent.cancel")}
        pending={busy}
        onConfirm={() => asked && void remove(asked)}
      />
    </>
  );
}
