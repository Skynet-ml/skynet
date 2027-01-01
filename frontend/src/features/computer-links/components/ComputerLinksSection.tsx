"use client";

import { OwnerOnly } from "@/shared/ui/owner-only";
import * as React from "react";

import { useBroadcastOn } from "@/features/broadcast-mode";
import { useEngineOn } from "@/features/devices";
import type { LinkedComputer, PhoneAccessState } from "@/features/local-engine/types";
import { ManagedNote, useManagedPolicy } from "@/features/managed-policy";
import { publicAddressOf, useConnect } from "@/features/t3-connect";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { pairedMay } from "@/shared/lib/paired-may";
import { PairedFields, PairedMay } from "@/shared/ui/paired-may";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Desktop } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RowList } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { useComputerLinks } from "../hooks/use-computer-links";
import { useSshComputers } from "../hooks/use-ssh-computers";
import { accessLabel } from "../text";
import { HERE, useBalancing } from "../weights";
import { AccountComputers } from "./AccountComputers";
import { ComputerRow } from "./ComputerRow";
import { ConnectDialog } from "./ConnectDialog";
import { InviteDialog, InviteToDialog } from "./InviteDialog";
import { LinkedChatsDialog } from "./LinkedChatsDialog";
import { LinkedPortsDialog } from "./LinkedPortsDialog";
import { LinkedStartDialog } from "./LinkedStartDialog";
import { LinkedImportDialog, LinkedSchedulesDialog } from "./LinkedWorkDialogs";
import { SshComputers } from "./SshComputers";
import { ThisComputerRows } from "./ThisComputerRows";
import { WeightSelect } from "./WeightSelect";
import { WslOnly } from "./WslOnly";

/** What opens for the work of a linked computer, and the first call of its dialog. */
const WORK = [
  ["schedules", "POST /local/engine/v1/linkedSchedules/watch"],
  ["import", "POST /local/engine/v1/linkedImport/scan"],
] as const;

type Device = PhoneAccessState["computers"][number];
/** The link that the person ends, and its direction. */
type Ask = { kind: "linked" | "guest" | "ssh"; id: string; name: string };

const deviceName = ({ label, os }: Device) => label ?? os ?? msg("computer_links.computer");

/** An import that did not end is repaired only through a link that works and has full access. */
const canRepair = ({ access, status }: LinkedComputer) => access === "full-access" && status !== "expired";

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

/** With `refused` the organization allows no links: only the name of this computer and the way to end a link stay. */
function Links({ refused }: { refused: boolean }) {
  const { linked, looks, access, failed, retry, refresh, disconnect, remove } = useComputerLinks();
  const ssh = useSshComputers(refresh);
  const mayRevoke = usePairedMay("POST /local/engine/v1/phoneAccess/revokeDevice");
  const mayDisconnect = usePairedMay("POST /local/engine/v1/computerLinks/disconnect");
  const { state: account } = useConnect();
  const connectRefused = useManagedPolicy("limits.connect") !== null;
  const [ask, setAsk] = React.useState<Ask | null>(null);
  // The dialog keeps its text while it closes.
  const [shown, setShown] = React.useState<Ask | null>(null);
  const [balancing, changeBalancing] = useBalancing();
  const [ending, setEnding] = React.useState(false);
  const [chatsOf, setChatsOf] = React.useState<LinkedComputer | null>(null);
  const [workOf, setWorkOf] = React.useState<{ kind: "schedules" | "import"; computer: LinkedComputer } | null>(null);
  const [portsOf, setPortsOf] = React.useState<LinkedComputer | null>(null);
  const open = (next: Ask) => {
    setAsk(next);
    setShown(next);
  };
  const end = async () => {
    if (!ask) return;
    setEnding(true);
    await { linked: disconnect, guest: remove, ssh: ssh.remove }[ask.kind](ask.id);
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
  const unfinished = linked.find(({ environmentId, unfinishedImport }) => environmentId === shown?.id && unfinishedImport);
  const overSsh = new Set(ssh.state?.computers.map(({ environmentId }) => environmentId));
  const byCode = linked.filter(({ environmentId }) => !overSsh.has(environmentId));
  const canUse = (computer: LinkedComputer) =>
    !refused && computer.access === "full-access" && computer.status === "online";
  // Its open ports stay while it is away, so the person can still close them.
  const portsButton = (computer: LinkedComputer) =>
    computer.access === "full-access" &&
    computer.status !== "expired" && (
      <Button
        size="sm"
        variant="ghost"
        aria-label={msg("computer_links.ports.title", { name: computer.name })}
        onClick={() => setPortsOf(computer)}
      >
        {msg("computer_links.ports.button")}
      </Button>
    );
  const workButtons = (computer: LinkedComputer) =>
    WORK.filter(([, call]) => pairedMay(call)).map(([kind]) => (
      <Button
        key={kind}
        size="sm"
        variant="ghost"
        aria-label={msg(`computer_links.${kind}.title`, { name: computer.name })}
        onClick={() => setWorkOf({ kind, computer })}
      >
        {msg(`computer_links.${kind}.button`)}
      </Button>
    ));
  const chatsButton = (computer: LinkedComputer) => (
    <Button
      size="sm"
      variant="ghost"
      aria-label={msg("computer_links.chats.open", { name: computer.name })}
      onClick={() => setChatsOf(computer)}
    >
      {msg("computer_links.chats.button")}
    </Button>
  );
  const publicAddress = publicAddressOf(account);
  const addresses = [...access.addresses, ...(publicAddress ? [{ url: publicAddress }] : [])];
  const reachable = addresses.length > 0 && !access.blocked;
  return (
    <>
      <PairedFields call="POST /local/engine/v1/computerLinks/changeHere">
        <ThisComputerRows />
      </PairedFields>
      {linked
        .filter(({ unfinishedImport }) => unfinishedImport)
        .map((computer) => (
          <p key={computer.environmentId} role="status" className="mt-3 ps-7 text-xs text-pretty text-amber-700 dark:text-amber-300">
            {msg(canRepair(computer) ? "computer_links.unfinished_import" : "computer_links.unfinished_import.no_access", {
              name: computer.name,
            })}
          </p>
        ))}
      {(!refused || byCode.length > 0) && (
        <SettingsRow
          icon={Desktop}
          label={msg("computer_links.linked")}
          description={msg("computer_links.linked.hint")}
        >
          {!refused && (
            <PairedMay call="POST /local/engine/v1/computerLinks/connect">
              <ConnectDialog onConnected={refresh} />
            </PairedMay>
          )}
        </SettingsRow>
      )}
      {byCode.length > 0 && (
        <RowList className="ps-7">
          {byCode.map((computer) => (
            <ComputerRow
              key={computer.environmentId}
              name={computer.name}
              kind={looks[computer.environmentId]?.kind}
              detail={linkedDetail(computer)}
              onRemove={
                mayDisconnect
                  ? () => open({ kind: "linked", id: computer.environmentId, name: computer.name })
                  : undefined
              }
            >
              {canUse(computer) && chatsButton(computer)}
              {canUse(computer) && workButtons(computer)}
              {canUse(computer) && (
                <PairedMay call="POST /local/engine/v1/computerLinks/inviteTo">
                  <InviteToDialog environmentId={computer.environmentId} name={computer.name} />
                </PairedMay>
              )}
              {portsButton(computer)}
            </ComputerRow>
          ))}
        </RowList>
      )}
      {!refused && !connectRefused && account?.computers && (
        <OwnerOnly>
          <AccountComputers
            computers={account.computers}
            linked={linked}
            emailSignIn={account.emailSignIn}
            onConnected={refresh}
          />
        </OwnerOnly>
      )}
      <OwnerOnly>
        <SshComputers
          ssh={ssh}
          refused={refused}
          looks={looks}
          onRemove={({ environmentId, name }) => open({ kind: "ssh", id: environmentId, name })}
          actions={({ environmentId }) => {
            const computer = linked.find((one) => one.environmentId === environmentId);
            return (
              computer && (
                <>
                  {canUse(computer) && chatsButton(computer)}
                  {canUse(computer) && workButtons(computer)}
                  {portsButton(computer)}
                </>
              )
            );
          }}
        />
      </OwnerOnly>
      {!refused && linked.some(({ access: most, status }) => most !== "full-access" && status !== "expired") && (
        <p className="ps-7 pb-2 text-xs text-pretty text-muted-foreground">{msg("computer_links.chats.needs_full")}</p>
      )}
      {linked.some(canUse) && (
        <>
          <PairedFields call="POST /local/engine/v1/computerLinks/start">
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
          </PairedFields>
        </>
      )}
      {portsOf && (
        <LinkedPortsDialog
          environmentId={portsOf.environmentId}
          name={portsOf.name}
          onClose={() => setPortsOf(null)}
        />
      )}
      {chatsOf && (
        <LinkedChatsDialog
          environmentId={chatsOf.environmentId}
          name={chatsOf.name}
          open
          onOpenChange={(next) => !next && setChatsOf(null)}
        />
      )}
      {workOf?.kind === "schedules" && (
        <LinkedSchedulesDialog {...workOf.computer} onClose={() => setWorkOf(null)} />
      )}
      {workOf?.kind === "import" && <LinkedImportDialog {...workOf.computer} onClose={() => setWorkOf(null)} />}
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
          {reachable && !refused && (
            <PairedMay call="POST /local/engine/v1/computerLinks/invite">
              <InviteDialog addresses={addresses} />
            </PairedMay>
          )}
        </SettingsRow>
      )}
      {access.computers.length > 0 && (
        <RowList className="ps-7">
          {access.computers.map((device) => (
            <ComputerRow
              key={device.id}
              name={deviceName(device)}
              detail={guestDetail(device)}
              onRemove={
                mayRevoke ? () => open({ kind: "guest", id: device.id, name: deviceName(device) }) : undefined
              }
            />
          ))}
        </RowList>
      )}
      {shown && (
        <ConfirmDialog
          open={ask !== null}
          onOpenChange={(next) => !next && !ending && setAsk(null)}
          title={msg("computer_links.remove_title")}
          description={[
            msg(shown.kind === "ssh" ? "computer_links.ssh.remove" : `computer_links.remove_${shown.kind}`, {
              name: shown.name,
            }),
            unfinished &&
              msg(
                canRepair(unfinished)
                  ? "computer_links.unfinished_import.remove"
                  : "computer_links.unfinished_import.remove_no_access",
                { name: shown.name },
              ),
          ]
            .filter(Boolean)
            .join(" ")}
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
      <WslOnly />
    </section>
  );
}

/** Links this computer to the user's other ones, straight over their network. Nothing while the engine is off. */
export function ComputerLinksSection() {
  return useEngineOn() ? <Section /> : null;
}
