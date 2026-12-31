/** What the device files share: the ids of devices on other hosts, and the address of T3's device hub. */
import type { T3Connection } from "./connection.ts";
import { LocalChatError, type DeviceTarget, type LocalDevicePlatform } from "./types.ts";

export const LOCAL_HOST = "local";
/** A device that starts from the settings belongs to no chat. T3 uses the id only as the key of the session. */
export const NO_CHAT = "skynet-devices";
export const PLATFORMS = ["ios", "android"] as const;
const BASE = { ios: "/api/device-hub/vendor/serve-sim", android: "/api/device-hub/vendor/serve-emu" } as const;

export interface DevicePlace {
  readonly host: string;
  readonly deviceId: string;
}

/** Two hosts can use the same id, so a device of another host carries the name of its host: `host/device`. */
export const deviceKey = (host: string, deviceId: string): string => (host === LOCAL_HOST ? deviceId : `${host}/${deviceId}`);

export function devicePlace(target: DeviceTarget): DevicePlace {
  const match = typeof target.deviceId === "string" ? /^(?:([a-zA-Z0-9][a-zA-Z0-9_-]{0,127})\/)?([^-/][^/]{0,255})$/.exec(target.deviceId) : null;
  if (!match || !PLATFORMS.includes(target.platform)) throw new LocalChatError("invalid", "The device is not valid.");
  return { host: match[1] ?? LOCAL_HOST, deviceId: match[2]! };
}

export function hubAddress(connection: T3Connection, host: string, platform: LocalDevicePlatform, path: string, query: Record<string, string> = {}): URL {
  const url = new URL(`${BASE[platform]}${path}`, connection.http.baseUrl);
  url.search = new URLSearchParams({ ...query, hostId: host }).toString();
  return url;
}
