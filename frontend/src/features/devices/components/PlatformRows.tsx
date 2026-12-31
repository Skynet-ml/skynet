"use client";

import { msg } from "@/shared/lib/messages";
import { AppleLogo, ArrowSquareOut, DeviceMobile } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { StatusPill } from "@/shared/ui/status-badge";

import type { DeviceGap, PlatformStatus } from "../types";

/** The page that gives the missing tool. A runtime or a virtual device comes from an app on the computer. */
const TOOL_PAGE: Partial<Record<DeviceGap, string>> = {
  xcode: "https://apps.apple.com/app/xcode/id497799835",
  android_sdk: "https://developer.android.com/studio",
};

/** What this computer has and misses for each platform. */
export function PlatformRows({ platforms }: { platforms: readonly PlatformStatus[] }) {
  return platforms.map(({ platform, gap }) => {
    const page = gap && TOOL_PAGE[gap];
    return (
      <SettingsRow
        key={platform}
        icon={platform === "ios" ? AppleLogo : DeviceMobile}
        label={msg(`devices.platform_${platform}`)}
        description={msg(gap ? `devices.gap_${gap}` : `devices.ready_${platform}`)}
        inline={!page}
      >
        {page ? (
          <Button asChild variant="outline" size="sm" className="self-start">
            <a href={page} target="_blank" rel="noreferrer">
              {msg(gap === "xcode" ? "devices.get_xcode" : "devices.get_android_sdk")}
              <ArrowSquareOut className="size-3.5" aria-hidden="true" />
            </a>
          </Button>
        ) : (
          <StatusPill tone={gap ? "pending" : "success"}>
            {msg(gap ? "devices.not_ready" : "devices.ready")}
          </StatusPill>
        )}
      </SettingsRow>
    );
  });
}
