"use client";

import type * as React from "react";

import { ManagedRow } from "@/features/managed-policy";
import { msg } from "@/shared/lib/messages";
import {
  AgentRobot,
  ArrowsClockwise,
  DeviceMobile,
  HardDrive,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import type { Device, DeviceActions, DevicesLoad, PlatformStatus } from "../types";
import { DeviceList, DeviceListSkeleton } from "./DeviceList";
import { DeviceProjectAccess } from "./DeviceProjectAccess";
import { PlatformRows } from "./PlatformRows";

/** Settings > Devices: what this computer needs, who may use the devices, and the list. */
export function DevicesSettings({
  load,
  enabled,
  onEnabled,
  devices,
  platforms,
  sourceOf,
  agentsAllowed,
  onAgentsAllowed,
  actions,
  children,
}: {
  load: DevicesLoad;
  /** Null: the engine did not say it yet. */
  enabled: boolean | null;
  onEnabled: (on: boolean) => void;
  devices: Device[];
  platforms: PlatformStatus[];
  agentsAllowed: boolean;
  onAgentsAllowed: (allowed: boolean) => void;
  actions: DeviceActions;
  sourceOf: (device: Device) => string | null;
  /** The other places with devices, and the versions of the helper programs. */
  children?: React.ReactNode;
}) {
  const maySetUp = usePairedMay("POST /local/engine/v1/devices/setUp");
  const mayAllow = usePairedMay("POST /local/engine/v1/devices/setAgentsAllowed");
  const mayRefresh = usePairedMay("POST /local/engine/v1/devices/refresh");
  const off = load === "off";
  return (
    <div className="flex flex-col">
      <SettingsRow
        icon={HardDrive}
        label={msg("devices.support")}
        description={msg("devices.support_hint")}
        inline
      >
        <Switch
          checked={load === "loading" || enabled === true}
          disabled={load === "loading" || enabled === null || !maySetUp}
          onCheckedChange={onEnabled}
          aria-label={msg("devices.support")}
        />
      </SettingsRow>
      {!off && (
        <>
          <SettingsRow
            icon={AgentRobot}
            label={msg("devices.agents")}
            description={msg("devices.agents_hint")}
            inline
          >
            <Switch
              checked={agentsAllowed}
              disabled={!mayAllow}
              onCheckedChange={onAgentsAllowed}
              aria-label={msg("devices.agents")}
            />
          </SettingsRow>
          <ManagedRow paths={["enableAgentDeviceAccess"]}>
            <DeviceProjectAccess />
          </ManagedRow>
          {load === "ready" && <PlatformRows platforms={platforms} />}
          {children}
        </>
      )}
      <section className="flex flex-col gap-2 py-3">
        <div className="flex min-h-8 items-center">
          <SettingsHeading icon={DeviceMobile}>{msg("devices.on_this_computer")}</SettingsHeading>
          <RetryIconButton
            label={msg("devices.refresh")}
            icon={ArrowsClockwise}
            onClick={actions.refresh}
            disabled={load === "loading" || !mayRefresh}
          />
        </div>
        <div className="ps-7">
          {load === "loading" && <DeviceListSkeleton />}
          {off && <p className="text-xs text-muted-foreground">{msg("devices.settings_empty")}</p>}
          {load === "failed" && (
            <InlineErrorRow title={msg("devices.failed")} message={msg("devices.failed_hint")} />
          )}
          {load === "ready" &&
            (devices.length > 0 ? (
              <DeviceList devices={devices} actions={actions} sourceOf={sourceOf} />
            ) : (
              <p className="text-xs text-muted-foreground">{msg("devices.settings_empty")}</p>
            ))}
        </div>
      </section>
    </div>
  );
}
