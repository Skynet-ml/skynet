"use client";

import { useEffect, useState } from "react";
import { useSession } from "next-auth/react";
import { toast } from "react-toastify";
import { useWait } from "@/shared/hooks/use-wait";
import { getSetupBilling, updateSetupBilling } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { Wallet } from "@/shared/ui/icons";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { LoadingArea } from "@/shared/ui/loading-area";

/** The account's choice of whether new runs bill setup checks to the balance only. */
export function SetupBillingSetting() {
  const { data: session } = useSession();
  const owner = session?.user?.email ?? "";
  return <SetupBillingSwitch key={owner} owner={owner} />;
}

function SetupBillingSwitch({ owner }: { owner: string }) {
  // Null until the server answers, so the switch never shows a guessed value.
  const [fromWallet, setFromWallet] = useState<boolean | null>(null);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  const wait = useWait({
    key: "first-load:setup-billing",
    subject: attempt,
    active: !!owner && fromWallet === null && !failed,
    failed,
  });

  useEffect(() => {
    let cancelled = false;
    if (!owner) return;
    setFailed(false);
    getSetupBilling()
      .then((result) => {
        if (!cancelled) setFromWallet(result.from_wallet);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [owner, attempt]);

  const save = async (next: boolean) => {
    if (saving || fromWallet === null) return;
    const previous = fromWallet;
    setFromWallet(next);
    setSaving(true);
    try {
      const result = await updateSetupBilling({ from_wallet: next });
      setFromWallet(result.from_wallet);
      toast.success(msg("settings.saved"));
    } catch {
      setFromWallet(previous);
      toast.error(msg("settings.setup_billing.save_error"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <LoadingArea wait={wait}>
      <SettingsRow
        inline
        icon={Wallet}
        label={<span id="settings-setup-billing">{msg("settings.setup_billing.label")}</span>}
        description={
          <span id="settings-setup-billing-hint">{msg("settings.setup_billing.description")}</span>
        }
      >
        {failed ? (
          <RetryIconButton
            label={msg("settings.retry")}
            onClick={() => setAttempt((value) => value + 1)}
          />
        ) : owner && fromWallet === null ? (
          <Bone className="h-5 w-9 rounded-full" />
        ) : (
          <Switch
            checked={fromWallet ?? true}
            disabled={!owner || saving}
            onCheckedChange={(next) => void save(next)}
            aria-labelledby="settings-setup-billing"
            aria-describedby="settings-setup-billing-hint"
            aria-busy={saving}
          />
        )}
      </SettingsRow>
    </LoadingArea>
  );
}
