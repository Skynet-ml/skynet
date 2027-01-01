"use client";

import * as React from "react";

import type { GuestLinkOverview } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { UserPlus } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";

import { useGuestOverview } from "../hooks/use-guest-overview";
import { AccessItem } from "./AccessItem";

type Link = GuestLinkOverview["links"][number];

function guestDetail({ guestName, expiresAt }: Link): string {
  if (expiresAt && Date.parse(expiresAt) <= Date.now()) return msg("guest_link.expired");
  return guestName ? msg("guest_link.joined", { name: guestName }) : msg("guest_link.nobody");
}

/** T3's switch for guest links, and every link that is open. Off always works, on needs the public address. */
export function GuestLinksSetting({ canTurnOn, hideNames }: { canTurnOn: boolean; hideNames: boolean }) {
  const guests = useGuestOverview();
  const { overview } = guests;
  const [ask, setAsk] = React.useState<"off" | Link | null>(null);
  // The dialog keeps its text while it closes.
  const [shown, setShown] = React.useState<"off" | Link | null>(null);
  const open = (next: "off" | Link) => {
    setAsk(next);
    setShown(next);
  };
  const confirm = async () => {
    if (!ask) return;
    const worked = await (ask === "off" ? guests.setEnabled(false) : guests.close(ask.chatId, ask.id));
    if (worked) setAsk(null);
  };

  if (guests.failed)
    return (
      <InlineErrorRow
        className="mt-3"
        message={msg("guest_link.error.load")}
        action={<RetryIconButton label={msg("notifications.retry")} onClick={guests.retry} />}
      />
    );
  const links = overview?.links ?? [];
  return (
    <>
      <PrefSwitch
        icon={UserPlus}
        label={msg("guest_link.setting")}
        description={msg(canTurnOn || overview?.enabled ? "guest_link.setting.hint" : "guest_link.setting.needs")}
        checked={overview && overview.enabled}
        disabled={!overview || guests.changing || (!overview.enabled && !canTurnOn)}
        onChange={(enabled) => {
          if (enabled) void guests.setEnabled(true);
          else if (links.length > 0) open("off");
          else void guests.setEnabled(false);
        }}
      />
      {!hideNames && links.length > 0 && (
        <RowList className="ps-7">
          {links.map((link) => (
            <RemovableRow key={link.id}>
              <AccessItem
                icon={UserPlus}
                name={link.title}
                detail={guestDetail(link)}
                removeLabel={msg("guest_link.stop_aria", { name: link.title })}
                onRemove={() => open(link)}
              />
            </RemovableRow>
          ))}
        </RowList>
      )}
      {shown && (
        <ConfirmDialog
          open={ask !== null}
          onOpenChange={(next) => !next && setAsk(null)}
          title={msg(shown === "off" ? "guest_link.off_title" : "guest_link.stop_title")}
          description={msg(shown === "off" ? "guest_link.off_body" : "guest_link.stop_body")}
          confirmLabel={msg(shown === "off" ? "guest_link.off_confirm" : "guest_link.stop")}
          cancelLabel={msg("phone_access.cancel")}
          variant="danger"
          pending={guests.changing}
          pendingName="guest-links"
          onConfirm={() => void confirm()}
        />
      )}
    </>
  );
}
