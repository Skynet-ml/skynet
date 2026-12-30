"use client";

import {
  AgentRobot,
  AppleLogo,
  ArrowsClockwise,
  ArrowSquareOut,
  DeviceMobile,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { StatusPill } from "@/shared/ui/status-badge";
import { text } from "../text";
import type { Device, DeviceActions, DeviceGap, DevicesLoad, PlatformStatus } from "../types";
import { DeviceList, DeviceListSkeleton } from "./DeviceList";

/** The page that gives the missing tool. A runtime or a virtual device comes from an app on the computer. */
const TOOL_PAGE: Partial<Record<DeviceGap, string>> = {
  xcode: "https://apps.apple.com/app/xcode/id497799835",
  android_sdk: "https://developer.android.com/studio",
};

/** Settings > Devices: what this computer needs, who may use the devices, and the list. */
export function DevicesSettings({
  load,
  devices,
  platforms,
  agentsAllowed,
  onAgentsAllowed,
  actions,
}: {
  load: DevicesLoad;
  devices: Device[];
  platforms: PlatformStatus[];
  agentsAllowed: boolean;
  onAgentsAllowed: (allowed: boolean) => void;
  actions: DeviceActions;
}) {
  return (
    <div className="flex flex-col">
      <SettingsRow
        icon={AgentRobot}
        label={text("agents")}
        description={text("agents_hint")}
        inline
      >
        <Switch
          checked={agentsAllowed}
          onCheckedChange={onAgentsAllowed}
          aria-label={text("agents")}
        />
      </SettingsRow>
      {load === "ready" &&
        platforms.map(({ platform, gap }) => {
          const page = gap && TOOL_PAGE[gap];
          return (
            <SettingsRow
              key={platform}
              icon={platform === "ios" ? AppleLogo : DeviceMobile}
              label={text(`platform_${platform}`)}
              description={text(gap ? `gap_${gap}` : `ready_${platform}`)}
              inline={!page}
            >
              {page ? (
                <Button asChild variant="outline" size="sm" className="self-start">
                  <a href={page} target="_blank" rel="noreferrer">
                    {text(`get_${gap}`)}
                    <ArrowSquareOut className="size-3.5" aria-hidden="true" />
                  </a>
                </Button>
              ) : (
                <StatusPill tone={gap ? "pending" : "success"}>
                  {text(gap ? "not_ready" : "ready")}
                </StatusPill>
              )}
            </SettingsRow>
          );
        })}
      <section className="flex flex-col gap-2 py-3">
        <div className="flex min-h-8 items-center">
          <SettingsHeading icon={DeviceMobile}>{text("on_this_computer")}</SettingsHeading>
          <RetryIconButton
            label={text("refresh")}
            icon={ArrowsClockwise}
            onClick={actions.refresh}
            disabled={load === "loading"}
          />
        </div>
        <div className="ps-7">
          {load === "loading" && <DeviceListSkeleton />}
          {load === "failed" && (
            <InlineErrorRow title={text("failed")} message={text("failed_hint")} />
          )}
          {load === "ready" &&
            (devices.length > 0 ? (
              <DeviceList devices={devices} actions={actions} />
            ) : (
              <p className="text-xs text-muted-foreground">{text("settings_empty")}</p>
            ))}
        </div>
      </section>
    </div>
  );
}
