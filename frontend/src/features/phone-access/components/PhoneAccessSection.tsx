"use client";

import { OwnerOnly } from "@/shared/ui/owner-only";
import * as React from "react";

import { useBroadcastOn } from "@/features/broadcast-mode";
import { useEngineOn } from "@/features/devices";
import type { PhoneAccessState } from "@/features/local-engine/types";
import { publicAddressOf, useConnect } from "@/features/t3-connect";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Desktop, DeviceMobile, Globe, LinkSimple, ShareNetwork, X } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { NumberInput } from "@/shared/ui/number-input";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SETTINGS_ICON_CLASS, SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { usePhoneAccess } from "../hooks/use-phone-access";
import { SCOPE_OPTIONS } from "../lib/scopes";
import { PairDialog } from "./PairDialog";

type PairedDevice = PhoneAccessState["devices"][number];
/** What the person confirms. */
type Ask =
  | { kind: "network"; enabled: boolean }
  | { kind: "tailscale"; enabled: boolean }
  | { kind: "device"; device: PairedDevice }
  | { kind: "all" };

const deviceName = ({ label, os }: PairedDevice) => label ?? os ?? msg("phone_access.device");

function deviceSeen({ connected, lastSeenAt }: PairedDevice): string {
  if (connected) return msg("phone_access.connected");
  if (!lastSeenAt) return msg("phone_access.not_connected");
  return formatMsg("phone_access.last_seen", { time: formatRelativeTime(lastSeenAt) });
}

function askText(ask: Ask): { title: string; description: string; confirm: string } {
  switch (ask.kind) {
    case "network":
      return ask.enabled
        ? {
            title: msg("phone_access.network.on_title"),
            description: msg("phone_access.network.on_body"),
            confirm: msg("phone_access.restart_on"),
          }
        : {
            title: msg("phone_access.network.off_title"),
            description: msg("phone_access.network.off_body"),
            confirm: msg("phone_access.restart_off"),
          };
    case "tailscale":
      return ask.enabled
        ? {
            title: msg("phone_access.tailscale.on_title"),
            description: msg("phone_access.tailscale.on_body"),
            confirm: msg("phone_access.restart_on"),
          }
        : {
            title: msg("phone_access.tailscale.off_title"),
            description: msg("phone_access.tailscale.off_body"),
            confirm: msg("phone_access.restart_off"),
          };
    case "device":
      return {
        title: msg("phone_access.remove_title"),
        description: formatMsg("phone_access.remove_body", { name: deviceName(ask.device) }),
        confirm: msg("phone_access.remove"),
      };
    case "all":
      return {
        title: msg("phone_access.remove_all_title"),
        description: msg("phone_access.remove_all_body"),
        confirm: msg("phone_access.remove_all"),
      };
  }
}

/** How much a link gives, and its permissions by name on a click. */
function LinkScopes({ scopes }: { scopes: readonly string[] }) {
  const title = msg("phone_access.pair.permissions");
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          className="cursor-pointer rounded-sm underline decoration-border underline-offset-2 hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
        >
          {`${title} (${scopes.length})`}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" aria-label={title} className="w-max max-w-80 p-3">
        <ul className="flex flex-col gap-1 text-xs">
          {scopes.map((scope) => {
            const option = SCOPE_OPTIONS.find((item) => item.scope === scope);
            return <li key={scope}>{option ? msg(option.title) : <bdi>{scope}</bdi>}</li>;
          })}
        </ul>
      </PopoverContent>
    </Popover>
  );
}

function AccessItem({
  icon: Icon,
  name,
  detail,
  scopes,
  removeLabel,
  onRemove,
}: {
  icon: typeof Desktop;
  name: string;
  detail: string;
  scopes?: readonly string[];
  removeLabel: string;
  /** Without it, this browser may not remove the item. */
  onRemove: (() => void) | undefined;
}) {
  return (
    <div className="flex items-center gap-3 py-2">
      <Icon className={SETTINGS_ICON_CLASS} aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <p dir="auto" className="truncate text-sm text-foreground">
          {name}
        </p>
        <p className="text-xs text-muted-foreground">
          {detail}
          {!!scopes?.length && (
            <>
              <span aria-hidden="true"> · </span>
              <LinkScopes scopes={scopes} />
            </>
          )}
        </p>
      </div>
      {onRemove && (
        <TooltipButton tooltip={removeLabel}>
          <Button size="icon-sm" variant="ghost" aria-label={removeLabel} onClick={onRemove}>
            <X className="size-3.5" aria-hidden="true" />
          </Button>
        </TooltipButton>
      )}
    </div>
  );
}

function Section() {
  const access = usePhoneAccess();
  const mayPair = usePairedMay("POST /local/engine/v1/phoneAccess/createLink");
  const mayCancel = usePairedMay("POST /local/engine/v1/phoneAccess/cancelLink");
  const mayRemove = usePairedMay("POST /local/engine/v1/phoneAccess/revokeDevice");
  const mayRemoveAll = usePairedMay("POST /local/engine/v1/phoneAccess/revokeAllDevices");
  const { state } = access;
  const publicAddress = publicAddressOf(useConnect().state);
  const addresses = [...(state?.addresses ?? []), ...(publicAddress && !state?.blocked ? [{ url: publicAddress, appOnly: true }] : [])];
  // On a shared screen no name of a device shows, and nobody can remove one by accident.
  const covered = useBroadcastOn();
  const [ask, setAsk] = React.useState<Ask | null>(null);
  // The dialog keeps its text while it closes.
  const [shown, setShown] = React.useState<Ask | null>(null);
  const [port, setPort] = React.useState(443);
  const [removing, setRemoving] = React.useState(false);
  const open = (next: Ask) => {
    if (state) setPort(state.tailscalePort);
    setAsk(next);
    setShown(next);
  };
  const confirm = async () => {
    if (!ask) return;
    if (ask.kind === "network" || ask.kind === "tailscale") {
      const { enabled } = ask;
      const worked =
        ask.kind === "network"
          ? await access.setNetwork(enabled)
          : await access.setTailscale(enabled ? { enabled, port } : { enabled });
      if (worked) setAsk(null);
      return;
    }
    setRemoving(true);
    await (ask.kind === "all" ? access.removeAllDevices() : access.removeDevice(ask.device.id));
    setRemoving(false);
    setAsk(null);
  };
  // An organization's rule stops new access. It never stops a person who turns access off.
  const locked = (on: boolean) =>
    state === null || !state.canChange || access.changing || (state.blocked && !on);
  const hint = (text: string) =>
    state?.blocked
      ? msg("phone_access.blocked")
      : state && !state.canChange
        ? msg("phone_access.fixed")
        : text;
  const tailscaleSilent =
    state !== null &&
    state.tailscale &&
    !state.blocked &&
    !state.addresses.some(({ kind }) => kind === "tailscale");
  const text = shown && askText(shown);
  const items = state ? state.links.length + state.devices.length : 0;

  return (
    <section aria-labelledby="settings-phone" className="border-t border-border/40 pt-4">
      <SettingsHeading icon={DeviceMobile} id="settings-phone">
        {msg("phone_access.title")}
      </SettingsHeading>
      <p className="mt-0.5 ps-7 text-xs text-pretty text-muted-foreground">
        {msg("phone_access.description")}
      </p>
      {access.failed ? (
        <InlineErrorRow
          className="mt-3"
          message={msg("phone_access.load_failed")}
          action={<RetryIconButton label={msg("notifications.retry")} onClick={access.retry} />}
        />
      ) : (
        <>
          <OwnerOnly>
            <PrefSwitch
              icon={ShareNetwork}
              label={msg("phone_access.network")}
              description={hint(msg("phone_access.network.hint"))}
              checked={state && state.network}
              disabled={locked(state?.network ?? false)}
              onChange={(enabled) => open({ kind: "network", enabled })}
            />
            <PrefSwitch
              icon={Globe}
              label={msg("phone_access.tailscale")}
              description={
                tailscaleSilent
                  ? msg("phone_access.tailscale.silent")
                  : hint(msg("phone_access.tailscale.hint"))
              }
              checked={state && state.tailscale}
              disabled={locked(state?.tailscale ?? false)}
              onChange={(enabled) => open({ kind: "tailscale", enabled })}
            />
          </OwnerOnly>
          {state && (
            <SettingsRow
              icon={DeviceMobile}
              label={msg("phone_access.devices")}
              description={msg(
                covered
                  ? "broadcast_mode.hidden"
                  : addresses.length > 0
                  ? "phone_access.devices.hint"
                  : "phone_access.devices.closed",
              )}
            >
              {!covered && mayRemoveAll && state.devices.length > 1 && (
                <Button size="sm" variant="ghost" onClick={() => open({ kind: "all" })}>
                  {msg("phone_access.remove_all")}
                </Button>
              )}
              {!covered && mayPair && addresses.length > 0 && (
                <PairDialog
                  addresses={addresses}
                  browser={state.browser}
                  browserTailscale={state.browserTailscale}
                  links={state.links}
                />
              )}
            </SettingsRow>
          )}
          {state && !covered && items > 0 && (
            <RowList className="ps-7">
              {state.links.map((link) => (
                <RemovableRow key={link.id}>
                  <AccessItem
                    icon={LinkSimple}
                    name={link.label ?? msg("phone_access.open_link")}
                    detail={formatMsg("phone_access.link_made", {
                      time: formatRelativeTime(link.createdAt),
                    })}
                    scopes={link.scopes}
                    removeLabel={msg("phone_access.cancel_link")}
                    onRemove={mayCancel ? () => access.cancelLink(link.id) : undefined}
                  />
                </RemovableRow>
              ))}
              {state.devices.map((device) => (
                <RemovableRow key={device.id}>
                  <AccessItem
                    icon={device.kind === "desktop" ? Desktop : DeviceMobile}
                    name={deviceName(device)}
                    detail={deviceSeen(device)}
                    removeLabel={formatMsg("phone_access.remove_aria", {
                      name: deviceName(device),
                    })}
                    onRemove={mayRemove ? () => open({ kind: "device", device }) : undefined}
                  />
                </RemovableRow>
              ))}
            </RowList>
          )}
        </>
      )}
      {shown && text && (
        <ConfirmDialog
          open={ask !== null}
          onOpenChange={(next) => !next && setAsk(null)}
          title={text.title}
          description={text.description}
          confirmLabel={text.confirm}
          cancelLabel={msg("phone_access.cancel")}
          variant={shown.kind === "device" || shown.kind === "all" ? "danger" : "default"}
          pending={access.changing || removing}
          pendingName="phone-access"
          onConfirm={() => void confirm()}
        >
          {shown.kind === "tailscale" && shown.enabled && (
            <div className="flex items-center justify-between gap-3 text-sm">
              <span>{msg("phone_access.tailscale.port")}</span>
              <NumberInput
                size="sm"
                min={1}
                max={65535}
                value={port}
                onChange={setPort}
                disabled={access.changing}
                aria-label={msg("phone_access.tailscale.port")}
                className="w-32"
              />
            </div>
          )}
        </ConfirmDialog>
      )}
    </section>
  );
}

/** Pairs T3's own phone app with the chats of this Mac. Nothing while the engine is off. */
export function PhoneAccessSection() {
  return useEngineOn() ? <Section /> : null;
}
