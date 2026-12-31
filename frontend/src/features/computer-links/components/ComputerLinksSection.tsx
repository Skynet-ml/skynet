"use client";

import * as React from "react";

import { useBroadcastOn } from "@/features/broadcast-mode";
import { useEngineOn } from "@/features/devices";
import type { ComputerKind, LinkedComputer, PhoneAccessState } from "@/features/local-engine/types";
import { ManagedNote, useManagedPolicy } from "@/features/managed-policy";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Desktop, X } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SETTINGS_ICON_CLASS, SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { useComputerLinks } from "../hooks/use-computer-links";
import { accessLabel } from "../text";
import { HERE, useBalancing } from "../weights";
import { KIND_ICONS } from "../kinds";
import { ConnectDialog } from "./ConnectDialog";
import { InviteDialog } from "./InviteDialog";
import { LinkedChatsDialog } from "./LinkedChatsDialog";
import { LinkedStartDialog } from "./LinkedStartDialog";
import { ThisComputerRows } from "./ThisComputerRows";
import { WeightSelect } from "./WeightSelect";

type Device = PhoneAccessState["computers"][number];
/** The link that the person ends, and its direction. */
type Ask = { kind: "linked"; id: string; name: string } | { kind: "guest"; id: string; name: string };

const deviceName = ({ label, os }: Device) => label ?? os ?? msg("computer_links.computer");

function linkedDetail({ status, access, lastSeenAt }: LinkedComputer): string {
  if (status === "expired") return msg("computer_links.expired");
  if (status === "online") return `${msg("phone_access.connected")} · ${accessLabel(access)}`;
  const seen = lastSeenAt
    ? msg("phone_access.last_seen", { time: formatRelativeTime(lastSeenAt) })
    : msg("phone_access.not_connected");
  return `${seen} · ${accessLabel(access)}`;
}

function guestDetail({ connected, lastSeenAt }: Device): string {
  if (connected) return msg("phone_access.connected");
  return lastSeenAt
    ? msg("phone_access.last_seen", { time: formatRelativeTime(lastSeenAt) })
    : msg("phone_access.not_connected");
}

function ComputerRow({
  name,
  kind = "desktop",
  detail,
  onRemove,
  children,
}: {
  name: string;
  kind?: ComputerKind;
  detail: string;
  onRemove: () => void;
  children?: React.ReactNode;
}) {
  const removeLabel = msg("phone_access.remove_aria", { name });
  const Picture = KIND_ICONS[kind];
  return (
    <RemovableRow>
      <div className="flex items-center gap-3 py-2">
        <Picture className={SETTINGS_ICON_CLASS} aria-hidden="true" />
        <div className="flex min-w-0 flex-1 flex-col items-start">
          <p dir="auto" title={name} className="max-w-full truncate text-sm text-foreground">
            {name}
          </p>
          <p className="text-xs text-muted-foreground">{detail}</p>
        </div>
        {children}
        <TooltipButton tooltip={removeLabel}>
          <Button size="icon-sm" variant="ghost" aria-label={removeLabel} onClick={onRemove}>
            <X className="size-3.5" aria-hidden="true" />
          </Button>
        </TooltipButton>
      </div>
    </RemovableRow>
  );
}

/** With `refused` the organization allows no links: only the name of this computer and the way to end a link stay. */
function Links({ refused }: { refused: boolean }) {
  const { linked, looks, access, failed, retry, refresh, disconnect, remove } = useComputerLinks();
  const [ask, setAsk] = React.useState<Ask | null>(null);
  // The dialog keeps its text while it closes.
  const [shown, setShown] = React.useState<Ask | null>(null);
  const [balancing, changeBalancing] = useBalancing();
  const [ending, setEnding] = React.useState(false);
  const [chatsOf, setChatsOf] = React.useState<LinkedComputer | null>(null);
  const open = (next: Ask) => {
    setAsk(next);
    setShown(next);
  };
  const end = async () => {
    if (!ask) return;
    setEnding(true);
    await (ask.kind === "linked" ? disconnect(ask.id) : remove(ask.id));
    setEnding(false);
    setAsk(null);
  };
  if (failed)
    return (
      <InlineErrorRow
        className="mt-3"
        message={msg("computer_links.load_failed")}
        action={<RetryIconButton label={msg("notifications.retry")} onClick={retry} />}
      />
    );
  if (!linked || !access)
    return (
      <div role="status" aria-label={msg("computer_links.loading")} className="flex flex-col gap-3 py-3 ps-7">
        <Bone className="h-4 w-2/5" />
        <Bone className="h-4 w-3/5" />
      </div>
    );
  const canUse = (computer: LinkedComputer) => !refused && computer.access === "full-access" && computer.status === "online";
  const reachable = access.addresses.length > 0 && !access.blocked;
  return (
    <>
      <ThisComputerRows />
      {(!refused || linked.length > 0) && (
        <SettingsRow
          icon={Desktop}
          label={msg("computer_links.linked")}
          description={msg("computer_links.linked.hint")}
        >
          {!refused && <ConnectDialog onConnected={refresh} />}
        </SettingsRow>
      )}
      {linked.length > 0 && (
        <RowList className="ps-7">
          {linked.map((computer) => (
            <ComputerRow
              key={computer.environmentId}
              name={computer.name}
              kind={looks[computer.environmentId]?.kind}
              detail={linkedDetail(computer)}
              onRemove={() => open({ kind: "linked", id: computer.environmentId, name: computer.name })}
            >
              {canUse(computer) && (
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label={msg("computer_links.chats.open", { name: computer.name })}
                  onClick={() => setChatsOf(computer)}
                >
                  {msg("computer_links.chats.button")}
                </Button>
              )}
            </ComputerRow>
          ))}
        </RowList>
      )}
      {!refused && linked.some(({ access: most, status }) => most !== "full-access" && status !== "expired") && (
        <p className="ps-7 pb-2 text-xs text-pretty text-muted-foreground">{msg("computer_links.chats.needs_full")}</p>
      )}
      {linked.some(canUse) && (
        <>
          <SettingsRow
            icon={Desktop}
            label={msg("computer_links.start.title")}
            description={msg("computer_links.start.description")}
          >
            <LinkedStartDialog balancing={balancing} linked={linked} />
          </SettingsRow>
          <SettingsRow
            inline
            icon={Desktop}
            label={msg("computer_links.balance.title")}
            description={msg("computer_links.balance.description")}
          >
            <Switch
              aria-label={msg("computer_links.balance.title")}
              checked={balancing.enabled}
              onCheckedChange={(enabled) => changeBalancing({ enabled })}
            />
          </SettingsRow>
          <ul className="flex flex-col gap-2 ps-7 pb-2">
            {[
              ...linked.filter(canUse).map(({ environmentId, name }) => ({ id: environmentId, name })),
              { id: HERE, name: msg("computer_links.weight.here") },
            ].map(({ id, name }) => (
              <li key={id} className="flex min-w-0 items-center justify-between gap-3">
                <span dir="auto" title={name} className="min-w-0 truncate text-sm">
                  {name}
                </span>
                <WeightSelect
                  name={name}
                  value={balancing.weights[id]}
                  disabled={!balancing.enabled}
                  onChange={(weight) => changeBalancing({ weights: { ...balancing.weights, [id]: weight } })}
                />
              </li>
            ))}
          </ul>
        </>
      )}
      {chatsOf && (
        <LinkedChatsDialog
          environmentId={chatsOf.environmentId}
          name={chatsOf.name}
          open
          onOpenChange={(next) => !next && setChatsOf(null)}
        />
      )}
      {(!refused || access.computers.length > 0) && (
        <SettingsRow
          icon={Desktop}
          label={msg("computer_links.guests")}
          description={msg(
            access.blocked
              ? "phone_access.blocked"
              : reachable
                ? "computer_links.guests.hint"
                : "computer_links.guests.closed",
          )}
        >
          {reachable && !refused && <InviteDialog addresses={access.addresses} />}
        </SettingsRow>
      )}
      {access.computers.length > 0 && (
        <RowList className="ps-7">
          {access.computers.map((device) => (
            <ComputerRow
              key={device.id}
              name={deviceName(device)}
              detail={guestDetail(device)}
              onRemove={() => open({ kind: "guest", id: device.id, name: deviceName(device) })}
            />
          ))}
        </RowList>
      )}
      {shown && (
        <ConfirmDialog
          open={ask !== null}
          onOpenChange={(next) => !next && !ending && setAsk(null)}
          title={msg("computer_links.remove_title")}
          description={msg(`computer_links.remove_${shown.kind}`, { name: shown.name })}
          confirmLabel={msg("phone_access.remove")}
          cancelLabel={msg("computer_links.cancel")}
          variant="danger"
          pending={ending}
          pendingName="computer-unlink"
          onConfirm={() => void end()}
        />
      )}
    </>
  );
}

function Section() {
  const covered = useBroadcastOn();
  const policy = useManagedPolicy("limits.linkedEnvironments");
  return (
    <section aria-labelledby="settings-computer-links" className="border-t border-border/40 pt-4">
      <SettingsHeading icon={Desktop} id="settings-computer-links">
        {msg("computer_links.title")}
      </SettingsHeading>
      <p className="mt-0.5 ps-7 text-xs text-pretty text-muted-foreground">{msg("computer_links.description")}</p>
      {policy && (
        <ManagedNote
          policy={policy}
          text={msg("managed_policy.linked_computers", { organization: policy.organization })}
          className="mt-3"
        />
      )}
      {covered ? (
        <p className="mt-3 ps-7 text-xs text-muted-foreground">{msg("broadcast_mode.hidden")}</p>
      ) : (
        <Links refused={Boolean(policy)} />
      )}
    </section>
  );
}

/** Links this computer to the user's other ones, straight over their network. Nothing while the engine is off. */
export function ComputerLinksSection() {
  return useEngineOn() ? <Section /> : null;
}
