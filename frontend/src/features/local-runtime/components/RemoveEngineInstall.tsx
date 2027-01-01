"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { engineCall } from "@/features/local-engine";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Button } from "@/shared/ui/primitives/button";
import { PairedFields } from "@/shared/ui/paired-may";
import { announceChange } from "./ProviderSetup";

/** Deletes the engine's own download of a CLI. A copy that the user installed has no such button. */
export function RemoveEngineInstall({ account, label }: { account: string; label: string }) {
  const [offered, setOffered] = React.useState(false);
  const [asking, setAsking] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  React.useEffect(() => {
    let current = true;
    engineCall<boolean>("providers", "canRemoveInstall", account).then(
      (can) => current && setOffered(can),
      // Without an answer there is nothing to offer.
      () => {},
    );
    return () => {
      current = false;
    };
  }, [account]);
  if (!offered) return null;
  const name = `⁨${label}⁩`;
  const remove = async () => {
    setBusy(true);
    try {
      await engineCall("providers", "removeInstall", account);
      setOffered(false);
      announceChange();
    } catch {
      toast.error(formatMsg("local_providers.remove_install.failed", { name }));
    } finally {
      setBusy(false);
      setAsking(false);
    }
  };
  return (
    <div className="ps-7">
      <PairedFields call="POST /local/engine/v1/providers/removeInstall">
        <Button type="button" variant="outline" size="sm" onClick={() => setAsking(true)}>
          {formatMsg("local_providers.remove_install.action", { name })}
        </Button>
      </PairedFields>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        variant="danger"
        title={formatMsg("local_providers.remove_install.title", { name })}
        description={formatMsg("local_providers.remove_install.help", { name })}
        confirmLabel={msg("local_providers.remove_install.confirm")}
        cancelLabel={msg("shared.agent.cancel")}
        pending={busy}
        onConfirm={() => void remove()}
      />
    </div>
  );
}
