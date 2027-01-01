import type { DeviceHost, DeviceSource } from "@/features/local-engine/types";

import type { Device } from "../types";

/** The settings of a device can be read and changed on this computer and over SSH only. */
export function takesTools(kind: DeviceHost["kind"] | undefined): boolean {
  return kind === "local" || kind === "ssh";
}

/** Gives the name of the source of a device, or null for a device of this computer. */
export function sourceNames(hosts: readonly DeviceHost[]): (device: Device) => string | null {
  return (device) => {
    const host = hosts.find((item) => item.id === device.host);
    return host && host.kind !== "local" ? host.name : null;
  };
}

const START: Record<DeviceSource["kind"], object> = {
  ssh: { address: "" },
  expo: { maxMinutes: 30, idleMinutes: 10, maxDevices: 2 },
  simlock: { address: "", maxDevices: 2, maxMinutes: 60 },
};

/** A new source with the start values, and an id that no other source has. */
export function newSource(kind: DeviceSource["kind"]): DeviceSource {
  return { kind, id: `${kind}-${crypto.randomUUID().slice(0, 8)}`, name: "", ...START[kind] } as DeviceSource;
}
