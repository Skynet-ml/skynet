"use client";

import * as React from "react";

import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { engineCall } from "@/features/local-engine";
import type { MediaFile } from "@/features/local-engine/types";
import { toast } from "react-toastify";

import { useDeviceControls, useDeviceElements, useDeviceFold } from "../hooks/use-device-controls";
import { useDeviceScreen } from "../hooks/use-device-screen";
import { deviceActionFailed, useDevices } from "../hooks/use-devices";
import { useAgentDrives } from "../lib/agent-device";
import { addDevicePicture } from "../lib/device-pictures";
import { sourceNames, takesTools } from "../lib/device-sources";
import { floatDevice, useShownDevice } from "../lib/floating-device";
import { DeviceMenu } from "./DeviceMenu";
import { DeviceSetup } from "./DeviceSetup";
import { DeviceTab } from "./DeviceTab";
import { DeviceTools } from "./DeviceTools";
import { HostDetail } from "./HostDiagnostics";
import { DeviceView3d, type DeviceView3dHandle } from "./DeviceView3d";

/** The one tablet that T3 has a keyboard for. */
const hasMagicKeyboard = ({ platform, name }: { platform: string; name: string }) =>
  platform === "ios" && /^iPad Pro 13-inch \(M5\)$/i.test(name);

/**
 * The devices of this computer beside a chat, with the live screen of one.
 *
 * `active` is false while another tab is in front. The video and the setup wait until it is true.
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
  const own = useDevices({
    chatId: chatId ?? undefined,
    onNewId: (id, newId) => {
      if (openId === id) onOpen(newId);
    },
  });
  const { load, devices, hosts, actions, lose, target, needsSetUp } = own;
  const maySetUp = usePairedMay("POST /local/engine/v1/deviceHosts/finishSetUp");
  // All that an open device offers needs this permission, so a link without it stays on the list.
  const mayOpen = usePairedMay("POST /local/engine/v1/devices/openScreen");
  // Undefined until the user opens or closes the setup, which opens by itself one time.
  const [settingUp, setSettingUp] = React.useState<boolean | undefined>(undefined);
  const device = mayOpen ? devices.find((item) => item.id === openId) : undefined;
  const host = hosts.find((item) => item.id === device?.host);
  const on = active && load === "ready" && device?.state === "on";
  const place = device ? target(device.id) : null;
  const live = on ? place : null;
  const { screen, canvas, ratio, hinge, send } = useDeviceScreen(live, lose);
  useShownDevice(on && device ? device.id : null);
  const agentDrives = useAgentDrives(device?.id ?? null);

  const hasTools = device !== undefined && takesTools(host?.kind) && !device.physical;
  const controls = useDeviceControls(hasTools ? live : null);
  const [toolsOpen, setToolsOpen] = React.useState(false);
  const [frames, setFrames] = React.useState(false);
  const elements = useDeviceElements(hasTools && toolsOpen && frames ? live : null);
  const { fold, folding, setClosed } = useDeviceFold(hasTools ? live : null, ratio);
  const [view3d, setView3d] = React.useState(false);
  const scene = React.useRef<DeviceView3dHandle>(null);
  // The id of the device that has the keyboard.
  const [keyboardOn, setKeyboardOn] = React.useState<string | null>(null);
  const takesKeyboard = view3d && hasTools && device !== undefined && hasMagicKeyboard(device);
  const keyboard = takesKeyboard && keyboardOn === device.id;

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
  const touch = (from: { x: number; y: number }, to: { x: number; y: number }) =>
    send({ type: "touch", from, to });

  return (
    <>
      <DeviceTab
        load={load}
        devices={devices}
        openId={mayOpen ? openId : null}
        onOpen={onOpen}
        actions={actions}
        screen={screen}
        ratio={ratio}
        onTouch={touch}
        onKey={(key) => send({ type: "key", key })}
        onButton={(button) => send({ type: "button", button })}
        onRotate={keyboard ? null : () => send({ type: "rotate" })}
        onPicture={() => void takePicture()}
        agentDrives={agentDrives}
        onSettings={onSettings}
        onSetUp={() => setSettingUp(true)}
        sourceOf={sourceNames(hosts)}
        hosts={hosts}
        leased={host?.kind === "simlock"}
        menu={
          <DeviceMenu
            controls={hasTools ? controls : null}
            view3d={view3d}
            onView3d={setView3d}
            onRestoreView={() => {
              if (hasTools && !hinge)
                void controls.act({ type: "setOrientation", value: keyboard ? "landscape_right" : "portrait" });
              scene.current?.restore();
            }}
            keyboard={takesKeyboard ? keyboard : null}
            onKeyboard={(attached) => {
              if (!device) return;
              if (attached) void controls.act({ type: "setOrientation", value: "landscape_right" });
              setKeyboardOn(attached ? device.id : null);
            }}
            fold={fold}
            folding={folding}
            onFold={setClosed}
            hinge={hinge}
            onPosition={(position) => send({ type: "fold", position })}
            onFloat={() => {
              if (!device) return;
              floatDevice({ chatId, deviceId: device.id });
              onOpen(null);
            }}
            disabled={!on}
          />
        }
        tools={
          hasTools && toolsOpen && place ? (
            <>
              <DeviceTools key={place.deviceId} target={place} controls={controls} frames={frames} onFrames={setFrames} />
              {host?.detail && <HostDetail detail={host.detail} />}
            </>
          ) : null
        }
        onTools={hasTools ? () => setToolsOpen(!toolsOpen) : null}
        elements={elements}
        view3d={
          view3d && device && on ? (
            <DeviceView3d
              ref={scene}
              name={device.name}
              picture={canvas}
              ratio={ratio}
              angle={hinge ? hinge.angle : fold && (fold.angle ?? (fold.closed ? 0 : 180))}
              keyboard={keyboard}
              onTouch={touch}
              onBroken={() => {
                setView3d(false);
                toast.error(msg("devices.view_3d_failed"), { toastId: "device-3d" });
              }}
            />
          ) : null
        }
      />
      <DeviceSetup
        open={maySetUp && (settingUp ?? (active && needsSetUp && load !== "loading"))}
        onOpenChange={setSettingUp}
        devices={own}
        onSources={onSettings}
      />
    </>
  );
}
