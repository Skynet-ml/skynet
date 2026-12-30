"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { MediaFile } from "@/features/local-engine/types";

import { useDeviceScreen } from "../hooks/use-device-screen";
import { deviceActionFailed, useDevices } from "../hooks/use-devices";
import { addDevicePicture } from "../lib/device-pictures";
import { DeviceTab } from "./DeviceTab";

/**
 * The devices of this computer beside a chat, with the live screen of one.
 *
 * `active` is false while another tab is in front. The search and the video wait until it is true.
 */
export function DevicesPane({
  chatId,
  openId,
  onOpen,
  active,
  onSettings,
}: {
  chatId: string | null;
  openId: string | null;
  onOpen: (id: string | null) => void;
  active: boolean;
  onSettings: () => void;
}) {
  const { load, devices, actions, lose, target } = useDevices({
    chatId: chatId ?? undefined,
    setsUp: active,
    onNewId: (id, newId) => {
      if (openId === id) onOpen(newId);
    },
  });
  const device = devices.find((item) => item.id === openId);
  const place = device ? target(device.id) : null;
  const { screen, ratio, send } = useDeviceScreen(
    active && load === "ready" && device?.state === "on" ? place : null,
    lose,
  );

  const takePicture = async () => {
    if (!device || !place) return;
    try {
      const { mimeType, base64 } = await engineCall<MediaFile>("devices", "picture", place);
      const data = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
      const file = new File([data], `${device.name}.${mimeType === "image/jpeg" ? "jpg" : "png"}`, { type: mimeType });
      if (!addDevicePicture(file)) deviceActionFailed();
    } catch {
      deviceActionFailed();
    }
  };

  return (
    <DeviceTab
      load={load}
      devices={devices}
      openId={openId}
      onOpen={onOpen}
      actions={actions}
      screen={screen}
      ratio={ratio}
      onTouch={(from, to) => send({ type: "touch", from, to })}
      onKey={(key) => send({ type: "key", key })}
      onButton={(button) => send({ type: "button", button })}
      onRotate={() => send({ type: "rotate" })}
      onPicture={() => void takePicture()}
      // T3 does not tell when an agent uses a device.
      agentDrives={false}
      onTakeOver={() => {}}
      onSettings={onSettings}
    />
  );
}
