"use client";

import { msg } from "@/shared/lib/messages";
import { DeviceMobile, Play, Square } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Bone, TextBone } from "@/shared/ui/skeleton";
import { StatusPill } from "@/shared/ui/status-badge";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import type { Device, DeviceActions, DeviceState } from "../types";

const TONE = { off: "cancelled", starting: "running", on: "success", lost: "failed" } as const;

const GROUPS: Array<{
  name: "group_running" | "group_phones" | "group_ios" | "group_android";
  has: (device: Device) => boolean;
}> = [
  { name: "group_running", has: (d) => d.state !== "off" },
  { name: "group_phones", has: (d) => d.state === "off" && d.physical },
  {
    name: "group_ios",
    has: (d) => d.state === "off" && !d.physical && d.platform === "ios",
  },
  {
    name: "group_android",
    has: (d) => d.state === "off" && !d.physical && d.platform === "android",
  },
];

export function DeviceStatus({ state, physical }: { state: DeviceState; physical: boolean }) {
  const name = physical && state === "on" ? "connected" : state;
  return <StatusPill tone={TONE[state]}>{msg(`devices.state_${name}`)}</StatusPill>;
}

/** The devices in groups, the running ones first. A row opens the device, and its button starts or stops it. */
export function DeviceList({
  devices,
  actions,
  onOpen,
  sourceOf,
}: {
  devices: Device[];
  actions: Pick<DeviceActions, "start" | "stop">;
  /** Without it, the rows do not open. */
  onOpen?: (id: string) => void;
  /** The name of the source of a device, or null for a device of this computer. */
  sourceOf: (device: Device) => string | null;
}) {
  return (
    <div className="flex flex-col gap-4">
      {GROUPS.map(({ name, has }) => {
        const rows = devices.filter(has);
        if (rows.length === 0) return null;
        return (
          <section key={name} aria-label={msg(`devices.${name}`)}>
            <p className="pb-1 text-xs text-muted-foreground">{msg(`devices.${name}`)}</p>
            <ul>
              {rows.map((device) => (
                <DeviceRow
                  key={device.id}
                  device={device}
                  actions={actions}
                  onOpen={onOpen}
                  source={sourceOf(device)}
                />
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}

function DeviceRow({
  device,
  actions,
  onOpen,
  source,
}: {
  device: Device;
  actions: Pick<DeviceActions, "start" | "stop">;
  onOpen?: (id: string) => void;
  source: string | null;
}) {
  const { id, name, version, physical, state } = device;
  const running = state !== "off";
  const may = usePairedMay("POST /local/engine/v1/devices/start");
  const label = msg(running ? "devices.stop_named" : "devices.start_named", { name });
  const Icon = running ? Square : Play;
  const about = (
    <>
      <DeviceMobile className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="flex min-w-0 flex-1 flex-col items-start">
        <span dir="auto" className="max-w-full truncate text-sm font-medium" title={name}>
          {name}
        </span>
        <span className="max-w-full truncate text-xs text-muted-foreground">
          <bdi>{version}</bdi>
          {source !== null && (
            <>
              {" · "}
              <bdi>{source}</bdi>
            </>
          )}
        </span>
      </span>
      {running && <DeviceStatus state={state} physical={physical} />}
    </>
  );
  const box = "flex min-h-12 min-w-0 flex-1 items-center gap-3 py-1.5 text-start";
  return (
    <li className="flex items-center gap-1 border-b border-border/40 last:border-b-0">
      {onOpen ? (
        <button
          type="button"
          onClick={() => onOpen(id)}
          className={`${box} cursor-pointer transition-colors hover:bg-accent/50`}
        >
          {about}
        </button>
      ) : (
        <div className={box}>{about}</div>
      )}
      {/* A real phone has its own power button. */}
      {physical ? (
        <span className="size-8 shrink-0" aria-hidden="true" />
      ) : (
        <TooltipButton tooltip={label}>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={label}
            className="shrink-0 text-muted-foreground"
            disabled={!may}
            onClick={() => (running ? actions.stop(id) : actions.start(id))}
          >
            <Icon className="size-3.5" aria-hidden="true" />
          </Button>
        </TooltipButton>
      )}
    </li>
  );
}

export function DeviceListSkeleton() {
  return (
    <div role="status" aria-label={msg("devices.loading")} className="flex flex-col">
      {[0, 1, 2, 3].map((row) => (
        <div
          key={row}
          className="flex min-h-12 items-center gap-3 border-b border-border/40 py-1.5 last:border-b-0"
        >
          <Bone className="size-4" />
          <span className="flex flex-1 flex-col items-start gap-1">
            <span className="text-sm">
              <TextBone>{"iPhone 17 Pro"}</TextBone>
            </span>
            <span className="text-xs">
              <TextBone>{"iOS 26.2"}</TextBone>
            </span>
          </span>
        </div>
      ))}
    </div>
  );
}
