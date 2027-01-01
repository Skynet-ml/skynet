"use client";

import * as React from "react";
import { createPortal } from "react-dom";

import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { DeviceMobile, SidebarSimple, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { useDeviceScreen } from "../hooks/use-device-screen";
import { useDevices } from "../hooks/use-devices";
import { useAgentDrives } from "../lib/agent-device";
import { deviceIsShown, floatDevice, useFloatingPlace } from "../lib/floating-device";
import { DeviceScreen } from "./DeviceTab";

const START = { width: 320, height: 420 };
const MIN = { width: 240, height: 280 };
const GAP = 12;
const STEP = 16;

interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** Keeps the whole window inside the view, and not smaller than its buttons need. */
export function insideView(box: Box, view: { width: number; height: number }): Box {
  const fit = (value: number, min: number, max: number) => Math.min(Math.max(value, min), Math.max(min, max));
  const width = fit(box.width, MIN.width, view.width - GAP * 2);
  const height = fit(box.height, MIN.height, view.height - GAP * 2);
  return {
    width,
    height,
    x: fit(box.x, GAP, view.width - width - GAP),
    y: fit(box.y, GAP, view.height - height - GAP),
  };
}

const view = () => ({ width: window.innerWidth, height: window.innerHeight });

/** The device that floats over this chat. Nothing while no device floats here. */
export function FloatingDevice({
  chatId,
  opened,
  onOpenTab,
}: {
  chatId: string | null;
  /** The device that the agent of this chat opened in its live turn. */
  opened: string | null;
  /** Shows the device in the panel, and tells whether a panel took it. */
  onOpenTab: (deviceId: string) => boolean;
}) {
  const place = useFloatingPlace();
  const may = usePairedMay("POST /local/engine/v1/devices/openScreen");
  React.useEffect(() => {
    if (opened !== null && chatId !== null && !deviceIsShown(opened)) floatDevice({ chatId, deviceId: opened });
  }, [opened, chatId]);
  if (!may || !place || place.chatId !== chatId) return null;
  return <Window key={place.deviceId} chatId={chatId} deviceId={place.deviceId} onOpenTab={onOpenTab} />;
}

function Window({
  chatId,
  deviceId,
  onOpenTab,
}: {
  chatId: string | null;
  deviceId: string;
  onOpenTab: (deviceId: string) => boolean;
}) {
  const { load, devices, lose, target } = useDevices({
    chatId: chatId ?? undefined,
    onNewId: (id, newId) => {
      if (id === deviceId) floatDevice({ chatId, deviceId: newId });
    },
  });
  // An agent names a device without the name of its source.
  const device = devices.find((item) => item.id === deviceId || item.id.endsWith(`/${deviceId}`));
  const on = load === "ready" && device?.state === "on";
  const { screen, ratio, send } = useDeviceScreen(on && device ? target(device.id) : null, lose);
  const drives = useAgentDrives(device?.id ?? null);
  const [box, setBox] = React.useState<Box>(() => {
    const { width, height } = view();
    return insideView({ ...START, x: width - START.width - GAP * 2, y: height - START.height - 120 }, { width, height });
  });
  React.useEffect(() => {
    const fit = () => setBox((old) => insideView(old, view()));
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
  }, []);
  const [drag, setDrag] = React.useState<{ x: number; y: number; box: Box; size: boolean } | null>(null);
  const start = (event: React.PointerEvent<HTMLElement>, size: boolean) => {
    if (event.target !== event.currentTarget && (event.target as HTMLElement).closest("button")) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    setDrag({ x: event.clientX, y: event.clientY, box, size });
  };
  const follow = (size: boolean) => ({
    onPointerDown: (event: React.PointerEvent<HTMLElement>) => start(event, size),
    onPointerMove: (event: React.PointerEvent<HTMLElement>) => {
      if (!drag || drag.size !== size) return;
      const [dx, dy] = [event.clientX - drag.x, event.clientY - drag.y];
      setBox(
        insideView(
          size
            ? { ...drag.box, width: drag.box.width + dx, height: drag.box.height + dy }
            : { ...drag.box, x: drag.box.x + dx, y: drag.box.y + dy },
          view(),
        ),
      );
    },
    onPointerUp: () => setDrag(null),
    onPointerCancel: () => setDrag(null),
    onKeyDown: (event: React.KeyboardEvent<HTMLElement>) => {
      if (event.target !== event.currentTarget) return;
      const move = { ArrowLeft: [-STEP, 0], ArrowRight: [STEP, 0], ArrowUp: [0, -STEP], ArrowDown: [0, STEP] }[event.key];
      if (!move) return;
      event.preventDefault();
      const [dx, dy] = move as [number, number];
      setBox((old) =>
        insideView(
          size
            ? { ...old, width: old.width + dx, height: old.height + dy }
            : { ...old, x: old.x + dx, y: old.y + dy },
          view(),
        ),
      );
    },
  });
  const name = device?.name ?? msg("devices.title");
  return createPortal(
    <section
      aria-label={msg("devices.floating")}
      className="fixed z-[48] flex flex-col border border-border bg-background shadow-lg"
      // The place is in pixels from the left in both directions of text.
      style={{ left: box.x, top: box.y, width: box.width, height: box.height }}
    >
      <div
        role="group"
        tabIndex={0}
        aria-label={msg("devices.float_move")}
        className="flex h-9 shrink-0 cursor-grab touch-none items-center gap-1 border-b border-border bg-[var(--surface-1)] px-2 outline-none focus-visible:ring-2 focus-visible:ring-ring active:cursor-grabbing"
        {...follow(false)}
      >
        <DeviceMobile className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        <bdi className="min-w-0 flex-1 truncate text-[13px]">{name}</bdi>
        <TooltipButton tooltip={msg("devices.float_to_tab")}>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={msg("devices.float_to_tab")}
            onClick={() => {
              if (onOpenTab(device?.id ?? deviceId)) floatDevice(null);
            }}
          >
            <SidebarSimple aria-hidden="true" />
          </Button>
        </TooltipButton>
        <TooltipButton tooltip={msg("devices.float_close")}>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={msg("devices.float_close")}
            onClick={() => floatDevice(null)}
          >
            <X aria-hidden="true" />
          </Button>
        </TooltipButton>
      </div>
      {drives && (
        <p role="status" className="truncate border-b border-border px-3 py-1 text-xs text-muted-foreground">
          {msg("devices.agent_drives")}
        </p>
      )}
      {on ? (
        <div className="flex min-h-0 flex-1 flex-col pb-4">
          <DeviceScreen
            name={name}
            ratio={ratio}
            onTouch={(from, to) => send({ type: "touch", from, to })}
            onKey={(key) => send({ type: "key", key })}
          >
            {screen}
          </DeviceScreen>
        </div>
      ) : (
        <div role="status" className="flex flex-1 items-center justify-center gap-2 p-4 text-center text-xs text-muted-foreground">
          {load === "loading" || device?.state === "starting" ? (
            <>
              <Spinner size="sm" now />
              {msg("devices.starting", { name })}
            </>
          ) : (
            msg(load === "failed" ? "devices.failed" : "devices.is_off", { name })
          )}
        </div>
      )}
      <div
        role="group"
        tabIndex={0}
        aria-label={msg("devices.float_resize")}
        className="absolute bottom-0 right-0 size-4 cursor-nwse-resize touch-none border-b-2 border-r-2 border-muted-foreground/50 outline-none focus-visible:border-ring"
        {...follow(true)}
      />
    </section>,
    document.body,
  );
}
