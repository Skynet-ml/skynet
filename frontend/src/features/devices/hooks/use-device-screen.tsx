import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, openEngineSession, type EngineSession } from "@/features/local-engine";
import type { DeviceInput, DeviceScreenEvent, DeviceTarget } from "@/features/local-engine/types";
import { useTabActive } from "@/shared/hooks/use-tab-active";
import { msg } from "@/shared/lib/messages";

import { createScreenPlayer } from "../lib/screen-player";
import { deviceActionFailed } from "./use-devices";

/** The shape of a phone, until the first picture tells the real one. */
const PHONE_RATIO = 9 / 19.5;

type DeviceHinge = NonNullable<Extract<DeviceScreenEvent, { type: "screen" }>["hinge"]>;

/**
 * Shows the live screen of one device and sends the user's taps and keys to it.
 *
 * `target` is null while no device is on the screen. `onLost` must keep its identity.
 */
export function useDeviceScreen(
  target: DeviceTarget | null,
  onLost: (id: string) => void,
): {
  screen: React.ReactNode;
  /** The live picture itself, for a view that draws it another way. */
  canvas: React.RefObject<HTMLCanvasElement | null>;
  ratio: number;
  /** How the hinge stands now, or null for a device without one. */
  hinge: DeviceHinge | null;
  send: (input: DeviceInput) => void;
} {
  const watched = useTabActive();
  const canvas = React.useRef<HTMLCanvasElement>(null);
  const session = React.useRef<EngineSession | null>(null);
  const [shape, setShape] = React.useState<{ id: string; ratio: number } | null>(null);
  const [hinge, setHinge] = React.useState<{ id: string; now: DeviceHinge | null } | null>(null);
  const { deviceId, platform, chatId } = target ?? {};

  React.useEffect(() => {
    if (!watched || deviceId === undefined || platform === undefined) return;
    const place: DeviceTarget = { deviceId, platform, ...(chatId === undefined ? {} : { chatId }) };
    let ended = false;
    const lose = () => {
      if (ended) return;
      ended = true;
      onLost(deviceId);
    };
    const player = createScreenPlayer({
      canvas: () => canvas.current,
      onRatio: (ratio) =>
        setShape((old) => (old?.id === deviceId && old.ratio === ratio ? old : { id: deviceId, ratio })),
      // A stream that is gone reports its own end.
      onBehind: () => void own.reply({ type: "refresh" }).catch(() => {}),
      onBroken: lose,
    });
    const own = openEngineSession<DeviceScreenEvent>("devices", "openScreen", [place], (event) => {
      if (event.type === "end" || event.value.type === "ended") lose();
      else if (!ended) {
        const now = event.value;
        if (now.type === "screen") setHinge({ id: deviceId, now: now.hinge ?? null });
        player.play(now);
      }
    });
    session.current = own;
    return () => {
      ended = true;
      session.current = null;
      own.detach();
      player.close();
    };
  }, [watched, deviceId, platform, chatId, onLost]);

  const send = (input: DeviceInput) => {
    const own = session.current;
    own?.reply(input).catch((error: unknown) => {
      // A tap that was on its way when the screen closed is not a failure.
      if (session.current !== own) return;
      if (error instanceof EngineError && error.reason === "key")
        toast.info(msg("devices.key_unsupported"), { toastId: "device-key" });
      else deviceActionFailed();
    });
  };

  return {
    screen: <canvas ref={canvas} className="size-full" />,
    canvas,
    ratio: shape !== null && shape.id === deviceId ? shape.ratio : PHONE_RATIO,
    hinge: hinge !== null && hinge.id === deviceId ? hinge.now : null,
    send,
  };
}
