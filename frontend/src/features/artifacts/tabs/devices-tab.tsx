"use client";

import { DEVICES_FOCUS, DevicesPane, useEngineOn } from "@/features/devices";
import { isEngineChat } from "@/features/local-engine";
import { useSettingsActions } from "@/features/settings";
import { msg } from "@/shared/lib/messages";
import { DeviceMobile } from "@/shared/ui/icons";

import type { TabProps, TabView } from "./registry";

/** Show the phones and simulators of this Mac. The tab remembers the open device. */
function DevicesBody({ ctx, tab, active }: TabProps) {
  const engineOn = useEngineOn();
  const { openTo } = useSettingsActions();
  // A tab of an earlier session can come back while the engine is off.
  if (!engineOn) return null;
  return (
    <DevicesPane
      chatId={ctx.chatKey !== null && isEngineChat(ctx.chatKey) ? ctx.chatKey : null}
      openId={tab.ref}
      onOpen={(id) => ctx.setTabRef?.(tab.id, id)}
      active={active && ctx.shown !== false}
      onSettings={() => openTo("code", DEVICES_FOCUS)}
    />
  );
}

/** The Devices tab: a list of phones and simulators, or the live screen of one. */
export const devicesTab: TabView = {
  name: () => msg("devices.title"),
  Label: () => (
    <>
      <DeviceMobile className="size-3.5 shrink-0" aria-hidden />
      {msg("devices.title")}
    </>
  ),
  Body: DevicesBody,
};
