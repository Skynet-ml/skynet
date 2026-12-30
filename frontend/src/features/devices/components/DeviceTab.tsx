"use client";

import { msg } from "@/shared/lib/messages";
import type { ComponentType, KeyboardEvent, PointerEvent, ReactNode } from "react";
import { useRef } from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  AgentRobot,
  ArrowClockwise,
  ArrowsClockwise,
  CaretLeft,
  DeviceMobile,
  House,
  Image as ImageIcon,
  Power,
  Rows,
  WarningCircle,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";
import type { Device, DeviceActions, DeviceButton, DevicesLoad } from "../types";
import { DeviceList, DeviceListSkeleton } from "./DeviceList";

/** The first start of a simulator takes about this long, until this computer has its own times. */
const FIRST_START_MS = 20_000;

interface DeviceTabProps {
  load: DevicesLoad;
  devices: Device[];
  /** The device on the screen. Null shows the list. */
  openId: string | null;
  onOpen: (id: string | null) => void;
  actions: DeviceActions;
  /** The live picture of the open device. It fills its parent. */
  screen: ReactNode;
  /** Width over height of the picture, after a rotation. */
  ratio: number;
  /** A tap or a swipe. The places go from 0 to 1, from the top left corner of the screen. */
  onTouch: (from: { x: number; y: number }, to: { x: number; y: number }) => void;
  /** One key, as `KeyboardEvent.key`. */
  onKey: (key: string) => void;
  onButton: (button: DeviceButton) => void;
  onRotate: () => void;
  /** Puts a picture of the screen in the message of the chat. */
  onPicture: () => void;
  /** An agent drives the device now. */
  agentDrives: boolean;
  onTakeOver: () => void;
  onSettings: () => void;
}

/** The devices tab of the side pane: a list, or one device with its live screen. */
export function DeviceTab(props: DeviceTabProps) {
  const open = props.devices.find((device) => device.id === props.openId);
  return (
    <div className="relative flex min-h-0 flex-1 flex-col">
      {open && props.load === "ready" ? (
        <OpenDevice {...props} device={open} />
      ) : (
        <Picker {...props} />
      )}
    </div>
  );
}

function ToolButton({
  label,
  icon: Icon,
  onClick,
  disabled,
  className,
}: {
  label: string;
  icon: ComponentType<{ className?: string }>;
  onClick: () => void;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <TooltipButton tooltip={label} side="bottom">
      <Button
        variant="ghost"
        size="icon-xs"
        aria-label={label}
        disabled={disabled}
        onClick={onClick}
        className="shrink-0"
      >
        <Icon className={className} aria-hidden="true" />
      </Button>
    </TooltipButton>
  );
}

const BAR =
  "flex h-11 shrink-0 items-center gap-1 border-b border-border bg-[var(--surface-1)] px-2";

function Picker({ load, devices, onOpen, actions, onSettings }: DeviceTabProps) {
  const empty = load === "ready" && devices.length === 0;
  return (
    <>
      <div className={BAR}>
        <p className="min-w-0 flex-1 truncate px-1 text-[13px] font-medium">{msg("devices.title")}</p>
        <ToolButton
          label={msg("devices.refresh")}
          icon={ArrowsClockwise}
          onClick={actions.refresh}
          disabled={load === "loading"}
        />
      </div>
      {load === "failed" ? (
        <Message icon={WarningCircle} title={msg("devices.failed")} description={msg("devices.failed_hint")}>
          <Button variant="outline" size="sm" onClick={actions.refresh}>
            {msg("devices.retry")}
          </Button>
        </Message>
      ) : empty ? (
        <Message icon={DeviceMobile} title={msg("devices.empty")} description={msg("devices.empty_hint")}>
          <Button variant="outline" size="sm" onClick={onSettings}>
            {msg("devices.see_missing")}
          </Button>
        </Message>
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto p-3">
          {load === "loading" ? (
            <DeviceListSkeleton />
          ) : (
            <DeviceList
              devices={devices}
              onOpen={onOpen}
              actions={{
                stop: actions.stop,
                // A start from here shows the device while it starts.
                start: (id) => {
                  actions.start(id);
                  onOpen(id);
                },
              }}
            />
          )}
        </div>
      )}
    </>
  );
}

function OpenDevice({
  device,
  onOpen,
  actions,
  screen,
  ratio,
  onTouch,
  onKey,
  onButton,
  onRotate,
  onPicture,
  agentDrives,
  onTakeOver,
}: DeviceTabProps & { device: Device }) {
  const { id, name, version, platform, physical, state } = device;
  const on = state === "on";
  return (
    <>
      <div className={BAR}>
        <ToolButton
          label={msg("devices.back_to_list")}
          icon={CaretLeft}
          className="rtl:-scale-x-100"
          onClick={() => onOpen(null)}
        />
        <p
          className="min-w-0 flex-1 truncate text-[13px] font-medium"
          title={`${name}, ${version}`}
        >
          <bdi>{name}</bdi>
        </p>
        <ToolButton label={msg("devices.picture")} icon={ImageIcon} onClick={onPicture} disabled={!on} />
        <ToolButton
          label={msg("devices.rotate")}
          icon={ArrowClockwise}
          onClick={onRotate}
          disabled={!on}
        />
        {!physical && (
          <ToolButton
            label={msg("devices.turn_off")}
            icon={Power}
            onClick={() => actions.stop(id)}
            disabled={state === "off"}
          />
        )}
      </div>
      {on && agentDrives && (
        <div
          role="status"
          className="flex h-[38px] shrink-0 items-center gap-2.5 border-b border-border px-3 text-[13px] text-muted-foreground"
        >
          <AgentRobot className="size-4 shrink-0" aria-hidden="true" />
          <span className="min-w-0 flex-1 truncate">{msg("devices.agent_drives")}</span>
          <Button variant="ghost" size="xs" onClick={onTakeOver}>
            {msg("devices.take_over")}
          </Button>
        </div>
      )}
      {state === "starting" && <Starting key={id} name={name} />}
      {state === "off" && (
        <Message icon={Power} title={msg("devices.is_off", { name })} description={msg("devices.is_off_hint")}>
          <Button size="sm" onClick={() => actions.start(id)}>
            {msg("devices.start")}
          </Button>
        </Message>
      )}
      {state === "lost" && (
        <Message
          icon={WarningCircle}
          title={msg("devices.lost", { name })}
          description={msg(physical ? "devices.lost_phone_hint" : "devices.lost_hint")}
        >
          <Button variant="outline" size="sm" onClick={() => actions.start(id)}>
            {msg("devices.reconnect")}
          </Button>
        </Message>
      )}
      {on && (
        <>
          <Screen name={name} ratio={ratio} onTouch={onTouch} onKey={onKey}>
            {screen}
          </Screen>
          {/* The device's own buttons keep their order in every language. */}
          <div dir="ltr" className="flex h-12 shrink-0 items-center justify-center gap-6">
            {platform === "android" && (
              <ToolButton
                label={msg("devices.button_back")}
                icon={CaretLeft}
                onClick={() => onButton("back")}
              />
            )}
            <ToolButton label={msg("devices.button_home")} icon={House} onClick={() => onButton("home")} />
            {platform === "android" && (
              <ToolButton
                label={msg("devices.button_recents")}
                icon={Rows}
                onClick={() => onButton("recents")}
              />
            )}
          </div>
        </>
      )}
    </>
  );
}

/** The live picture as large as the pane allows. It takes taps, swipes and keys. */
function Screen({
  name,
  ratio,
  onTouch,
  onKey,
  children,
}: Pick<DeviceTabProps, "ratio" | "onTouch" | "onKey"> & { name: string; children: ReactNode }) {
  const from = useRef<{ x: number; y: number } | null>(null);
  const place = (event: PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    const share = (value: number) => Math.min(1, Math.max(0, value));
    return {
      x: share((event.clientX - box.left) / box.width),
      y: share((event.clientY - box.top) / box.height),
    };
  };
  const press = (event: KeyboardEvent<HTMLDivElement>) => {
    // Tab leaves the screen, and shortcuts stay with the app.
    if (event.key === "Tab" || event.metaKey || event.ctrlKey || event.nativeEvent.isComposing)
      return;
    event.preventDefault();
    onKey(event.key);
  };
  return (
    <div className="[container-type:size] flex min-h-0 flex-1 items-center justify-center overflow-hidden mx-4 mt-4">
      <div
        role="application"
        aria-label={msg("devices.screen", { name })}
        tabIndex={0}
        dir="ltr"
        className="relative cursor-pointer touch-none select-none overflow-hidden border border-border bg-[var(--surface-1)] outline-none focus-visible:ring-2 focus-visible:ring-ring"
        style={{ aspectRatio: ratio, width: `min(100cqw, ${100 * ratio}cqh)` }}
        onPointerDown={(event) => {
          event.currentTarget.focus({ preventScroll: true });
          event.currentTarget.setPointerCapture(event.pointerId);
          from.current = place(event);
        }}
        onPointerUp={(event) => {
          if (from.current) onTouch(from.current, place(event));
          from.current = null;
        }}
        onPointerCancel={() => {
          from.current = null;
        }}
        onKeyDown={press}
      >
        {children}
      </div>
    </div>
  );
}

function Starting({ name }: { name: string }) {
  const wait = useWait({ key: "device-start", active: true, typicalMs: FIRST_START_MS });
  return (
    <div
      role="status"
      className="flex min-h-0 flex-1 flex-col items-center justify-center gap-6 p-6"
    >
      <Bone className="aspect-[9/19] h-[min(20rem,60%)]" />
      <WaitProgress wait={wait} label={msg("devices.starting", { name })} className="max-w-xs" />
    </div>
  );
}

function Message({
  icon,
  title,
  description,
  children,
}: {
  icon: ComponentType<{ className?: string }>;
  title: string;
  description: string;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-1 items-center justify-center p-6">
      <EmptyState
        icon={icon}
        iconWrap="tile"
        title={title}
        description={description}
        className="max-w-xs py-0 text-balance"
      >
        {children}
      </EmptyState>
    </div>
  );
}
