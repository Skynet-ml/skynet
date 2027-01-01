"use client";

import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import type { ComponentType, KeyboardEvent, PointerEvent, ReactNode } from "react";
import { useRef } from "react";

import type { DeviceElement, DeviceHost } from "@/features/local-engine/types";
import { cn } from "@/shared/lib/utils";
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
  SlidersHorizontal,
  Square,
  WarningCircle,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";
import type { Device, DeviceActions, DeviceButton, DevicesLoad } from "../types";
import { DeviceList, DeviceListSkeleton } from "./DeviceList";
import { HostDetail, HostWarnings } from "./HostDiagnostics";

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
  /** Null while the device must keep its side. */
  onRotate: (() => void) | null;
  /** Puts a picture of the screen in the message of the chat. */
  onPicture: () => void;
  /** An agent drives the device now. */
  agentDrives: boolean;
  onSettings: () => void;
  onSetUp: () => void;
  /** The name of the source of a device, or null for a device of this computer. */
  sourceOf: (device: Device) => string | null;
  /** The places that the devices come from. */
  hosts: readonly DeviceHost[];
  /** The source leases the device: it cannot turn or give a picture, and it goes back when it stops. */
  leased: boolean;
  /** The menu with the other actions of the open device. */
  menu: ReactNode;
  /** The tools beside the screen, and null while they are closed. */
  tools: ReactNode | null;
  /** Null for a device without tools. */
  onTools: (() => void) | null;
  /** The named things that show over the picture. */
  elements: readonly DeviceElement[];
  /** Another view that shows in place of the flat picture. */
  view3d: ReactNode | null;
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
  pressed,
  className,
}: {
  label: string;
  icon: ComponentType<{ className?: string }>;
  onClick: () => void;
  disabled?: boolean;
  /** For a button that shows or hides a part. */
  pressed?: boolean;
  className?: string;
}) {
  return (
    <TooltipButton tooltip={label} side="bottom">
      <Button
        variant="ghost"
        size="icon-xs"
        aria-label={label}
        aria-pressed={pressed}
        disabled={disabled}
        onClick={onClick}
        className={cn("shrink-0", pressed && "bg-accent")}
      >
        <Icon className={className} aria-hidden="true" />
      </Button>
    </TooltipButton>
  );
}

const BAR =
  "flex h-11 shrink-0 items-center gap-1 border-b border-border bg-[var(--surface-1)] px-2";

function Picker({ load, devices, hosts, onOpen, actions, onSettings, onSetUp, sourceOf }: DeviceTabProps) {
  const maySetUp = usePairedMay("POST /local/engine/v1/devices/setUp");
  const mayOpen = usePairedMay("POST /local/engine/v1/devices/openScreen");
  const mayRefresh = usePairedMay("POST /local/engine/v1/devices/refresh");
  const mayStopAll = usePairedMay("POST /local/engine/v1/deviceHosts/stopAll");
  const empty = load === "ready" && devices.length === 0;
  const failure = hosts.find((host) => host.kind === "local")?.detail;
  return (
    <>
      <div className={BAR}>
        <p className="min-w-0 flex-1 truncate px-1 text-[13px] font-medium">{msg("devices.title")}</p>
        {load === "ready" && devices.some((device) => !device.physical && device.state !== "off") && (
          <ToolButton label={msg("devices.stop_all")} icon={Square} onClick={actions.stopAll} disabled={!mayStopAll} />
        )}
        <ToolButton
          label={msg("devices.refresh")}
          icon={ArrowsClockwise}
          onClick={actions.refresh}
          disabled={load === "loading" || load === "off" || (load === "ready" && !mayRefresh)}
        />
      </div>
      {load === "off" ? (
        <Message icon={DeviceMobile} title={msg("devices.set_up_title")} description={msg("devices.set_up_hint")}>
          <Button size="sm" disabled={!maySetUp} onClick={onSetUp}>
            {msg("devices.set_up")}
          </Button>
        </Message>
      ) : load === "failed" ? (
        <Message icon={WarningCircle} title={msg("devices.failed")} description={msg("devices.failed_hint")}>
          <Button variant="outline" size="sm" onClick={actions.refresh}>
            {msg("devices.retry")}
          </Button>
          {failure && <HostDetail detail={failure} />}
        </Message>
      ) : empty ? (
        <Message icon={DeviceMobile} title={msg("devices.empty")} description={msg("devices.empty_hint")}>
          <Button variant="outline" size="sm" onClick={onSettings}>
            {msg("devices.see_missing")}
          </Button>
          <HostWarnings hosts={hosts} />
        </Message>
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto p-3">
          {load === "loading" ? (
            <DeviceListSkeleton />
          ) : (
            <>
              <HostWarnings hosts={hosts} />
              <DeviceList
                devices={devices}
                onOpen={mayOpen ? onOpen : undefined}
                sourceOf={sourceOf}
                actions={{
                  stop: actions.stop,
                  // A start from here shows the device while it starts.
                  start: (id) => {
                    actions.start(id);
                    onOpen(id);
                  },
                }}
              />
            </>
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
  sourceOf,
  leased,
  menu,
  tools,
  onTools,
  elements,
  view3d,
}: DeviceTabProps & { device: Device }) {
  const { id, name, version, platform, physical, state } = device;
  const on = state === "on";
  const source = sourceOf(device);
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
          title={[name, version, source].filter(Boolean).join(", ")}
        >
          <bdi>{name}</bdi>
        </p>
        {!leased && (
          <>
            <ToolButton label={msg("devices.picture")} icon={ImageIcon} onClick={onPicture} disabled={!on} />
            <ToolButton label={msg("devices.rotate")} icon={ArrowClockwise} onClick={() => onRotate?.()} disabled={!on || !onRotate} />
          </>
        )}
        {onTools && (
          <ToolButton
            label={msg("devices.tools")}
            icon={SlidersHorizontal}
            onClick={onTools}
            pressed={tools !== null}
            disabled={!on}
          />
        )}
        {menu}
        {!physical && (
          <ToolButton
            label={msg(leased ? "devices.give_back" : "devices.turn_off")}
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
        <div className="@container flex min-h-0 flex-1">
          <div className="flex min-h-0 min-w-0 flex-1 flex-col @2xl:flex-row">
            <div className="flex min-h-0 min-w-0 flex-1 flex-col">
              <div className="relative flex min-h-0 flex-1 flex-col">
                <DeviceScreen
                  name={name}
                  ratio={ratio}
                  onTouch={onTouch}
                  onKey={onKey}
                  elements={elements}
                  // The other view draws from this picture, so it stays mounted.
                  hidden={view3d !== null}
                >
                  {screen}
                </DeviceScreen>
                {view3d}
              </div>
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
            </div>
            {tools !== null && (
              <section
                aria-label={msg("devices.tools")}
                className="min-h-0 flex-1 overflow-y-auto border-t border-border p-3 @2xl:w-80 @2xl:flex-none @2xl:border-s @2xl:border-t-0"
              >
                {tools}
              </section>
            )}
          </div>
        </div>
      )}
    </>
  );
}

/** The live picture as large as the pane allows. It takes taps, swipes and keys. */
export function DeviceScreen({
  name,
  ratio,
  onTouch,
  onKey,
  elements = [],
  hidden = false,
  children,
}: Pick<DeviceTabProps, "ratio" | "onTouch" | "onKey"> & {
  name: string;
  elements?: readonly DeviceElement[];
  hidden?: boolean;
  children: ReactNode;
}) {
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
    <div
      className={cn(
        "[container-type:size] flex min-h-0 flex-1 items-center justify-center overflow-hidden mx-4 mt-4",
        hidden && "invisible",
      )}
    >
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
        {elements.map(({ label, x, y, width, height }, index) => (
          <span
            key={index}
            title={label}
            className="pointer-events-none absolute border border-primary"
            style={{
              left: `${x * 100}%`,
              top: `${y * 100}%`,
              width: `${width * 100}%`,
              height: `${height * 100}%`,
            }}
          >
            <bdi className="absolute start-0 top-0 max-w-full truncate bg-primary-fill px-1 text-[10px] leading-4 text-primary-foreground">
              {label}
            </bdi>
          </span>
        ))}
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
