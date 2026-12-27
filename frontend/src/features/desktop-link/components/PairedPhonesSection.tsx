"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import {
  listPhoneControlComputers,
  removePairedPhone,
  type PairedPhone,
  type PhoneControlComputer,
} from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { DeviceMobile, Trash } from "@/shared/ui/icons";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Spinner } from "@/shared/ui/spinner";

type Pairing = { phone: PairedPhone; computer: PhoneControlComputer };

/**
 * The rows of the paired phones list. It has no state, so a render test can
 * check it with fixed computers.
 */
export function PairedPhonesList({
  computers,
  formatDate,
  removing,
  onRemove,
}: {
  computers: PhoneControlComputer[];
  formatDate: (iso: string) => string;
  removing: string | null;
  onRemove: (pairing: Pairing) => void;
}) {
  const pairings = computers.flatMap((computer) =>
    computer.phones.map((phone) => ({ phone, computer })),
  );
  if (pairings.length === 0) {
    return (
      <p className="ps-7 text-xs text-muted-foreground">{msg("settings.security.phones.empty")}</p>
    );
  }
  return (
    <RowList className="flex flex-col gap-2.5 ps-7">
      {pairings.map(({ phone, computer }) => (
        <RemovableRow
          key={phone.id}
          className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5"
        >
          <div className="flex min-w-0 flex-col items-start">
            <p
              dir="auto"
              title={phone.name}
              className="max-w-full truncate text-sm font-medium text-foreground"
            >
              {phone.name}
            </p>
            <p className="text-xs text-muted-foreground">
              {formatMsg("settings.security.phones.paired", {
                computer: computer.name,
                date: formatDate(phone.created_at).replace(/\s/g, "\u00a0"),
              })}
            </p>
            {phone.removed && (
              <p role="status" className="text-xs text-foreground">
                {msg("settings.security.phones.offline")}
              </p>
            )}
          </div>
          {!phone.removed && (
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={formatMsg("settings.security.macs.remove_aria", { name: phone.name })}
              disabled={removing !== null}
              onClick={() => onRemove({ phone, computer })}
              className="shrink-0 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
            >
              {removing === phone.id ? <Spinner /> : <Trash className="size-4" />}
            </Button>
          )}
        </RemovableRow>
      ))}
    </RowList>
  );
}

const PAIRED_PHONES_KEY = "settings:paired-phones";

/** Start the read before the Security tab opens, so the list shows at once. */
export function prefetchPairedPhones(): void {
  void prefetchResource(PAIRED_PHONES_KEY, listPhoneControlComputers).catch(() => undefined);
}

/**
 * Settings > Security: the phones that can control a computer of this account.
 * The pairing email sends the person here. It shows nothing while the server
 * knows no computer with phone control.
 */
export function PairedPhonesSection({ formatDate }: { formatDate: (iso: string) => string }) {
  const { data, set, reload } = useCachedResource(PAIRED_PHONES_KEY, listPhoneControlComputers);
  const [confirm, setConfirm] = React.useState<Pairing | null>(null);
  const [removing, setRemoving] = React.useState<string | null>(null);

  async function remove({ phone }: Pairing) {
    const removed = (row: PairedPhone) => (row.id === phone.id ? { ...row, removed: true } : row);
    setRemoving(phone.id);
    try {
      await removePairedPhone(phone.id);
      if (data) set(data.map((computer) => ({ ...computer, phones: computer.phones.map(removed) })));
      // The server says when the computer confirmed it.
      reload();
      toast.success(msg("settings.security.phones.removed"));
      setConfirm(null);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.security.error")));
    } finally {
      setRemoving(null);
    }
  }

  if (!data?.length) return null;

  return (
    <>
      <SettingsRow
        inline
        icon={DeviceMobile}
        label={msg("settings.security.phones.label")}
        description={msg("settings.security.phones.description")}
      >
        <span />
      </SettingsRow>
      <PairedPhonesList
        computers={data}
        formatDate={formatDate}
        removing={removing}
        onRemove={setConfirm}
      />
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={msg("settings.security.phones.confirm_title")}
        description={formatMsg("settings.security.phones.confirm_body", {
          name: confirm?.phone.name ?? "",
          computer: confirm?.computer.name ?? "",
        })}
        confirmLabel={msg("settings.security.macs.remove")}
        cancelLabel={msg("settings.security.macs.cancel")}
        onConfirm={() => confirm && void remove(confirm)}
        variant="danger"
        pending={removing !== null}
      />
    </>
  );
}
